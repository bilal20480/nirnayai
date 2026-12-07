"""KYC orchestration (Feature 3). Each public method is one unit of work and ends by
recomputing the applicant's KYC status from the evidence gathered so far (docs/03 §4)."""

from __future__ import annotations

import io
import time
import uuid
from datetime import date, timedelta
from typing import Any

from PIL import Image
from sqlalchemy import func, select

from app.core.auth import Principal
from app.core.config import Settings
from app.core.crypto import BlindIndexer, Cipher, mask_mobile
from app.core.db import Database
from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.documents.checks import name_score
from app.documents.enums import DocStatus
from app.documents.models import Document, DocumentPage
from app.documents.pipeline import store_blob
from app.documents.storage import BlobStore
from app.events.outbox import emit
from app.intake import validators as V
from app.intake.enums import ApplicationStatus, ConsentPurpose
from app.intake.models import Applicant, Application, Consent
from app.kyc import liveness as LV
from app.kyc.face import MATCH, REVIEW, FaceEngine, NoFace, verdict
from app.kyc.models import KycCheck, KycProfile, LivenessSession, ProviderCache, ScreeningResult, WatchlistEntry
from app.kyc.otp import OtpService, RateLimiter
from app.kyc.providers import Providers, call_with_retry, cache_expiry
from app.kyc.screening import Entry, NameIndex, ScreeningIndex, parse_simple_csv, parse_un_xml
from app.vault.aadhaar_vault import AadhaarVault

OPEN = frozenset({ApplicationStatus.SUBMITTED.value, ApplicationStatus.IN_PROCESSING.value})
REKYC_YEARS = {"LOW": 10, "MEDIUM": 8, "HIGH": 2}  # RBI KYC Directions 2025, periodic updation
VALID_PAN = frozenset({"E", "EA", "ED"})


class KycService:
    def __init__(self, db: Database, cipher: Cipher, indexer: BlindIndexer, vault: AadhaarVault, blobs: BlobStore,
                 otp: OtpService, limiter: RateLimiter, providers: Providers, faces: FaceEngine, settings: Settings,
                 intake) -> None:
        self.db, self.cipher, self.indexer, self.vault, self.blobs = db, cipher, indexer, vault, blobs
        self.otp, self.limiter, self.p, self.faces, self.settings, self.intake = otp, limiter, providers, faces, settings, intake
        self.watchlist = ScreeningIndex()

    # ------------------------------------------------------------------ access helpers
    def _ctx(self, s, p: Principal, applicant_id: uuid.UUID, *, write: bool = True) -> tuple[Application, Applicant, KycProfile]:
        a = s.get(Applicant, applicant_id)
        if a is None:
            raise NotFound("Applicant not found.")
        app = s.get(Application, a.application_id)
        if app is None or (not p.is_staff and app.owner_id != p.user_id):
            raise NotFound("Applicant not found.")
        if write and app.status not in OPEN:
            raise Conflict("Identity checks run on submitted, open applications only.", extra={"current_status": app.status})
        prof = s.scalar(select(KycProfile).where(KycProfile.applicant_id == a.id))
        if prof is None:
            prof = KycProfile(application_id=app.id, applicant_id=a.id, status="NOT_STARTED", sources={}, reasons=[])
            s.add(prof)
            s.flush()
        return app, a, prof

    @staticmethod
    def _consented(s, applicant_id: uuid.UUID, purpose: ConsentPurpose) -> bool:
        row = s.scalar(select(Consent).where(Consent.applicant_id == applicant_id, Consent.purpose == purpose.value)
                       .order_by(Consent.created_at.desc(), Consent.id.desc()).limit(1))
        return bool(row and row.granted)

    def _require_consent(self, s, a: Applicant, purpose: ConsentPurpose) -> None:
        if not self._consented(s, a.id, purpose):
            raise Forbidden(f"Consent '{purpose.value.replace('_', ' ').lower()}' is needed from this applicant first.",
                            extra={"consent": purpose.value})

    @staticmethod
    def _log(s, a: Applicant, check: str, provider: str, outcome: str, p: Principal, detail: dict | None = None,
             started: float | None = None, cached: bool = False) -> None:
        s.add(KycCheck(applicant_id=a.id, check_type=check, provider=provider, outcome=outcome, detail=detail, cached=cached,
                       latency_ms=int((time.perf_counter() - started) * 1000) if started else None, actor_id=p.user_id))

    def _set_source(self, prof: KycProfile, key: str, value: dict[str, Any]) -> None:
        prof.sources = {**(prof.sources or {}), key: value}

    def _application_source(self, a: Applicant) -> dict[str, Any]:
        pers = a.personal or {}
        return {"name": a.full_name, "dob": pers.get("date_of_birth"), "gender": (pers.get("gender") or "")[:1] or None,
                "pincode": ((pers.get("current_address") or {}).get("pincode"))}

    # ------------------------------------------------------------------ overview
    def overview(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or (not p.is_staff and app.owner_id != p.user_id):
                raise NotFound("Application not found.")
            out = []
            for a in app.applicants:
                prof = s.scalar(select(KycProfile).where(KycProfile.applicant_id == a.id))
                out.append(self._present(s, app, a, prof, p))
            done = sum(1 for x in out if x["status"] == "VERIFIED")
            return {"application_id": str(app.id), "applicants": out, "verified": done, "total": len(out),
                    "complete": done == len(out)}

    def _present(self, s, app: Application, a: Applicant, prof: KycProfile | None, p: Principal) -> dict[str, Any]:
        src = (prof.sources if prof else None) or {}
        screening = None
        if p.is_staff:
            last = s.scalar(select(ScreeningResult).where(ScreeningResult.applicant_id == a.id).order_by(ScreeningResult.created_at.desc()).limit(1))
            if last:
                screening = {"id": str(last.id), "decision": last.decision, "best_score": last.best_score,
                             "candidates": last.candidates, "list_version": last.list_version, "reviewed_by": last.reviewed_by}
        steps = {
            "mobile": "DONE" if prof and prof.mobile_verified_at else "TODO",
            "pan": ("DONE" if prof and prof.pan_status in VALID_PAN and src.get("PAN", {}).get("name_match") else
                    "FAILED" if prof and prof.pan_status else "TODO"),
            "identity": "DONE" if prof and prof.method else "TODO",
            "liveness": ("DONE" if prof and prof.liveness_passed and prof.face_score is not None and prof.face_score >= REVIEW else
                         "REVIEW" if prof and prof.liveness_passed is False else "TODO"),
            "screening": ("DONE" if prof and prof.screening in ("CLEAR", "FALSE_POSITIVE") else
                          "REVIEW" if prof and prof.screening == "POTENTIAL" else "FAILED" if prof and prof.screening == "CONFIRMED" else "TODO"),
        }
        public_src = {k: {kk: vv for kk, vv in v.items() if kk not in ("photo_blob",)} for k, v in src.items()} if p.is_staff else \
            {k: {"verified": True} for k in src if k != "APPLICATION"}
        reasons = (prof.reasons or []) if prof else []
        if not p.is_staff:
            reasons = [r for r in reasons if r.get("audience") != "staff"]
        return {
            "applicant_id": str(a.id), "name": a.full_name, "role": a.role,
            "status": prof.status if prof else "NOT_STARTED", "method": prof.method if prof else None,
            "steps": steps, "reasons": reasons,
            "face_score": prof.face_score if prof and p.is_staff else None,
            "face_verdict": verdict(prof.face_score) if prof and prof.face_score is not None else None,
            "identity_confidence": prof.identity_confidence if prof else None,
            "risk_category": prof.risk_category if prof and p.is_staff else None,
            "rekyc_due_on": prof.rekyc_due_on.isoformat() if prof and prof.rekyc_due_on and p.is_staff else None,
            "sources": public_src, "screening": screening,
            "mobile_masked": mask_mobile(self.cipher.decrypt(a.mobile_enc)) if a.mobile_enc else None,
            "has_aadhaar": a.aadhaar_ref is not None,
            "consents": {cp.value: self._consented(s, a.id, cp) for cp in (ConsentPurpose.KYC_VERIFICATION, ConsentPurpose.DIGILOCKER)},
            "review": {"by": prof.reviewed_by, "note": prof.review_note} if prof and prof.reviewed_by and p.is_staff else None,
            "version": prof.version if prof else 0,
        }

    def present_one(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id, write=False)
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ mobile OTP
    def mobile_send(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            _, a, _ = self._ctx(s, p, applicant_id)
            if not a.mobile_enc:
                raise Conflict("Add a mobile number for this applicant first.")
            mobile = self.cipher.decrypt(a.mobile_enc)
        return self.otp.send("mobile", str(applicant_id) + ":" + mobile, mask_mobile(mobile))

    def mobile_verify(self, p: Principal, applicant_id: uuid.UUID, code: str) -> dict[str, Any]:
        with self.db.session() as s:
            _, a, _ = self._ctx(s, p, applicant_id)
            mobile = self.cipher.decrypt(a.mobile_enc) if a.mobile_enc else ""
        self.otp.verify("mobile", str(applicant_id) + ":" + mobile, code)
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            prof.mobile_verified_at = utcnow()
            self._log(s, a, "MOBILE_OTP", "sms", "PASS", p, {"mobile": mask_mobile(mobile)})
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ PAN
    def verify_pan(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            self._require_consent(s, a, ConsentPurpose.KYC_VERIFICATION)
            if not a.pan_enc:
                raise Conflict("Add the applicant's PAN first.")
            self.limiter.hit(f"pan:{a.id}", 10, timedelta(hours=1), s)
            pan = self.cipher.decrypt(a.pan_enc)
            name = a.full_name or ""
            dob = (a.personal or {}).get("date_of_birth") or ""
            key = self.indexer.index(f"{pan}|{name.upper()}|{dob}", purpose="pan-verify")
            started = time.perf_counter()
            cached = s.get(ProviderCache, key)
            if cached and cached.expires_at > utcnow():
                result, was_cached = cached.result, True
            else:
                r = call_with_retry("PAN verification", self.p.breakers["pan"], lambda: self.p.pan.verify(pan, name, dob))
                result, was_cached = r.as_dict(), False
                if cached:
                    cached.result, cached.expires_at = result, cache_expiry()
                else:
                    s.add(ProviderCache(cache_key=key, provider=self.p.pan.name, result=result, expires_at=cache_expiry()))
            prof.pan_status = result["pan_status"]
            self._set_source(prof, "PAN", {"status": result["pan_status"], "name_match": result["name_match"],
                                           "dob_match": result["dob_match"], "aadhaar_link": result["seeding"]})
            ok = result["pan_status"] in VALID_PAN and result["name_match"] and result["seeding"] != "R"
            self._log(s, a, "PAN", self.p.pan.name, "PASS" if ok else "FAIL", p, result, started, was_cached)
            self._recompute(s, app, a, prof, p)
            self._screen(s, app, a, prof, p, trigger="ONBOARDING")
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ Aadhaar e-KYC (OTP)
    def aadhaar_start(self, p: Principal, applicant_id: uuid.UUID, aadhaar: str | None) -> dict[str, Any]:
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            self._require_consent(s, a, ConsentPurpose.KYC_VERIFICATION)
            if aadhaar:
                try:
                    number = V.normalise_aadhaar(aadhaar)
                except ValueError as exc:
                    raise Unprocessable(str(exc), errors=[{"field": "aadhaar", "message": str(exc)}]) from exc
                a.aadhaar_ref, a.aadhaar_last4 = self.vault.store(number), number[-4:]
            if not a.aadhaar_ref:
                raise Unprocessable("Enter the Aadhaar number.", errors=[{"field": "aadhaar", "message": "Enter the Aadhaar number."}])
            ref = a.aadhaar_ref
        number = self.vault.reveal(ref)  # the single audited place where a full number is read
        person = call_with_retry("Aadhaar e-KYC", self.p.breakers["ekyc"], lambda: self.p.ekyc.lookup(number))
        if person is None:
            raise Conflict("This Aadhaar could not be verified. Check the number, or use DigiLocker or CKYC instead.")
        return self.otp.send("aadhaar", ref, mask_mobile(person.get("mobile") or "0000000000"))

    def aadhaar_verify(self, p: Principal, applicant_id: uuid.UUID, code: str) -> dict[str, Any]:
        with self.db.session() as s:
            _, a, _ = self._ctx(s, p, applicant_id)
            ref = a.aadhaar_ref
        if not ref:
            raise Conflict("Start Aadhaar verification first.")
        self.otp.verify("aadhaar", ref, code)
        number = self.vault.reveal(ref)
        person = self.p.ekyc.lookup(number) or {}
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            photo = self.p.registry.photo_bytes(person)
            photo_sha = store_blob(s, self.blobs, photo, "image/jpeg") if photo else None
            self._set_source(prof, "AADHAAR_EKYC", {
                "name": person.get("name"), "dob": person.get("dob"), "gender": person.get("gender"),
                "pincode": (person.get("address") or {}).get("pincode"), "last4": number[-4:], "photo_blob": photo_sha,
            })
            prof.method = prof.method or "AADHAAR_EKYC"
            self._log(s, a, "AADHAAR_EKYC", self.p.ekyc.name, "PASS", p, {"last4": number[-4:], "photo": bool(photo)})
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ DigiLocker
    def digilocker(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            self._require_consent(s, a, ConsentPurpose.DIGILOCKER)
            if not a.pan_enc:
                raise Conflict("Add the applicant's PAN first.")
            pan = self.cipher.decrypt(a.pan_enc)
            started = time.perf_counter()
            got = call_with_retry("DigiLocker", self.p.breakers["digilocker"], lambda: self.p.digilocker.issued_documents(pan))
            if not got:
                self._log(s, a, "DIGILOCKER", self.p.digilocker.name, "FAIL", p, {"reason": "no issued documents"}, started)
                raise Conflict("No issued PAN or Aadhaar was found in DigiLocker for this applicant.")
            docs = got["documents"]
            aad = next((d for d in docs if d["doctype"] == "ADHAR"), None)
            pan_doc = next(d for d in docs if d["doctype"] == "PANCR")
            self._set_source(prof, "DIGILOCKER", {
                "name": (aad or pan_doc)["name"], "dob": (aad or pan_doc).get("dob"), "gender": aad.get("gender") if aad else None,
                "pincode": ((aad or {}).get("address") or {}).get("pincode"), "last4": aad.get("aadhaar_last4") if aad else None,
                "documents": [d["doctype"] for d in docs],
            })
            if aad:  # issued Aadhaar = equivalent e-document: proof of identity and address
                prof.method = prof.method or "DIGILOCKER"
            self._log(s, a, "DIGILOCKER", self.p.digilocker.name, "PASS", p, {"documents": [d["doctype"] for d in docs]}, started)
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ CKYC
    def ckyc_search(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            _, a, _ = self._ctx(s, p, applicant_id)
            self._require_consent(s, a, ConsentPurpose.KYC_VERIFICATION)
            pan = self.cipher.decrypt(a.pan_enc) if a.pan_enc else None
        if not pan:
            raise Conflict("Add the applicant's PAN first.")
        hit = call_with_retry("CKYC", self.p.breakers["ckyc"], lambda: self.p.ckyc.search(pan))
        if not hit:
            return {"found": False}
        out = self.otp.send("ckyc", str(applicant_id), mask_mobile(hit["registered_mobile"] or "0000000000"))
        return {"found": True, "ckyc_masked": hit["ckyc_masked"], **out}

    def ckyc_verify(self, p: Principal, applicant_id: uuid.UUID, code: str) -> dict[str, Any]:
        self.otp.verify("ckyc", str(applicant_id), code)
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            pan = self.cipher.decrypt(a.pan_enc)
            hit = self.p.ckyc.search(pan) or {}
            person = hit.get("person", {})
            photo = self.p.registry.photo_bytes(person)
            photo_sha = store_blob(s, self.blobs, photo, "image/jpeg") if photo else None
            self._set_source(prof, "CKYC", {"name": person.get("name"), "dob": person.get("dob"), "gender": person.get("gender"),
                                            "pincode": (person.get("address") or {}).get("pincode"), "ckyc_masked": hit.get("ckyc_masked"),
                                            "photo_blob": photo_sha})
            prof.method = prof.method or "CKYC"
            self._log(s, a, "CKYC_DOWNLOAD", self.p.ckyc.name, "PASS", p, {"ckyc": hit.get("ckyc_masked")})
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ liveness + face match
    def liveness_start(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            _, a, _ = self._ctx(s, p, applicant_id)
            self._require_consent(s, a, ConsentPurpose.KYC_VERIFICATION)
            self.limiter.hit(f"liveness:{a.id}", 6, timedelta(hours=1), s)
            nonce, seq = LV.new_challenge()
            s.add(LivenessSession(nonce=nonce, applicant_id=a.id, sequence=seq, expires_at=utcnow() + timedelta(minutes=2)))
        return {"nonce": nonce, "sequence": seq, "expires_in": 120}

    def _reference_photo(self, s, a: Applicant, prof: KycProfile) -> tuple[str, bytes] | None:
        src = prof.sources or {}
        for key in ("AADHAAR_EKYC", "CKYC"):
            sha = (src.get(key) or {}).get("photo_blob")
            if sha:
                return key, self.blobs.get(sha)
        # fall back to the borrower's verified photo / ID document from Feature 2
        docs = s.scalars(select(Document).where(Document.applicant_id == a.id, Document.checklist_code.in_(["PHOTO", "PAN_CARD", "ADDRESS_PROOF"]),
                                                Document.status.in_([DocStatus.VERIFIED.value, DocStatus.NEEDS_REVIEW.value]))
                         .order_by(Document.created_at.desc())).all()
        for d in docs:
            page = s.scalar(select(DocumentPage).where(DocumentPage.document_id == d.id, DocumentPage.page_no == 1))
            data = self.blobs.get(page.image_sha256) if page and page.image_sha256 else (self.blobs.get(d.blob_sha256) if d.blob_sha256 and d.media_type != "application/pdf" else None)
            if data:
                try:
                    self.faces.analyse(data)
                    return f"DOCUMENT:{d.checklist_code}", data
                except NoFace:
                    continue
        return None

    def liveness_complete(self, p: Principal, applicant_id: uuid.UUID, nonce: str, frames: list[bytes]) -> dict[str, Any]:
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            sess = s.get(LivenessSession, nonce)
            if sess is None or sess.applicant_id != a.id:
                raise Conflict("This check is not valid. Start again.")
            if sess.used_at is not None:
                raise Conflict("This check was already used. Start again.")
            if sess.expires_at < utcnow():
                raise Conflict("This check expired. Start again and complete it within 2 minutes.")
            sess.used_at = utcnow()
            sequence = list(sess.sequence)
        started = time.perf_counter()
        result = LV.evaluate(self.faces, frames, sequence)
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            prof.liveness_passed = result.passed
            self._log(s, a, "LIVENESS", "active-challenge", "PASS" if result.passed else "REVIEW", p,
                      {**result.as_dict(), "sequence": sequence}, started)
            if result.reference is not None:
                # keep the frontal selfie (encrypted, KYC retention) as evidence; never the embedding
                buf = io.BytesIO()
                Image.open(io.BytesIO(frames[0])).convert("RGB").save(buf, "JPEG", quality=85)
                selfie_sha = store_blob(s, self.blobs, buf.getvalue(), "image/jpeg")
                self._set_source(prof, "SELFIE", {"photo_blob": selfie_sha, "poses": result.poses})
                ref = self._reference_photo(s, a, prof)
                if ref:
                    source, data = ref
                    try:
                        score = self.faces.similarity(result.reference, self.faces.analyse(data))
                        prof.face_score = round(score, 3)
                        self._log(s, a, "FACE_MATCH", f"sface:{source}", "PASS" if score >= MATCH else "REVIEW" if score >= REVIEW else "FAIL",
                                  p, {"score": round(score, 3), "against": source})
                    except NoFace:
                        self._log(s, a, "FACE_MATCH", f"sface:{source}", "ERROR", p, {"reason": "no face in reference"})
                else:
                    self._log(s, a, "FACE_MATCH", "sface", "PENDING", p, {"reason": "no reference photo yet"})
            self._recompute(s, app, a, prof, p)
            body = self._present(s, app, a, prof, p)
            body["liveness"] = result.as_dict()
            return body

    # ------------------------------------------------------------------ screening
    def _watchlist_version(self, s) -> str:
        n, latest = s.execute(select(func.count(), func.max(WatchlistEntry.created_at)).where(WatchlistEntry.active.is_(True))).one()
        return f"{n}:{latest.isoformat() if latest else '-'}"

    def _load_entries(self) -> list[Entry]:
        with self.db.session() as s:
            return [Entry(w.external_ref, w.list_name, w.entry_type, list(w.names), list(w.birth_dates or []), w.nationality)
                    for w in s.scalars(select(WatchlistEntry).where(WatchlistEntry.active.is_(True)))]

    def _screen(self, s, app: Application, a: Applicant, prof: KycProfile, p: Principal, trigger: str) -> None:
        version = self._watchlist_version(s)
        index = self.watchlist.get(version, self._load_entries)
        dob = (a.personal or {}).get("date_of_birth")
        names = {a.full_name or ""} | {v.get("name") for v in (prof.sources or {}).values() if isinstance(v, dict) and v.get("name")}
        hits: dict[str, dict] = {}
        for n in filter(None, names):
            for c in index.search(n, dob):
                if c["ref"] not in hits or c["score"] > hits[c["ref"]]["score"]:
                    hits[c["ref"]] = c
        cands = sorted(hits.values(), key=lambda c: -c["score"])
        potential = [c for c in cands if c["potential"]]
        decision = "POTENTIAL" if potential else "CLEAR"
        if prof.screening in ("FALSE_POSITIVE",) and potential and {c["ref"] for c in potential} <= set((prof.sources or {}).get("SCREEN_CLEARED_REFS", {}).get("refs", [])):
            decision = "FALSE_POSITIVE"
        s.add(ScreeningResult(applicant_id=a.id, list_version=version, best_score=cands[0]["score"] if cands else 0.0,
                              candidates=cands[:5], decision=decision, trigger=trigger))
        if prof.screening != "CONFIRMED":
            prof.screening = decision
        self._log(s, a, "SCREENING", "watchlist", "PASS" if decision in ("CLEAR", "FALSE_POSITIVE") else "REVIEW", p,
                  {"list_version": version, "candidates": len(cands), "potential": len(potential)})
        if decision == "POTENTIAL":
            emit(s, "screening.potential_match", app.id, {"applicant_id": str(a.id), "application_id": str(app.id), "refs": [c["ref"] for c in potential]})

    def screen(self, p: Principal, applicant_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            self._screen(s, app, a, prof, p, "ONBOARDING")
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    def screening_decision(self, p: Principal, applicant_id: uuid.UUID, decision: str, note: str) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only compliance staff can decide on screening matches.")
        if decision not in ("FALSE_POSITIVE", "CONFIRMED"):
            raise Unprocessable("Decision must be FALSE_POSITIVE or CONFIRMED.")
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id, write=False)
            last = s.scalar(select(ScreeningResult).where(ScreeningResult.applicant_id == a.id).order_by(ScreeningResult.created_at.desc()).limit(1))
            if last is None or last.decision not in ("POTENTIAL", "FALSE_POSITIVE"):
                raise Conflict("There is no open screening match to decide.")
            last.decision, last.reviewed_by, last.review_note = decision, p.user_id, note
            prof.screening = decision
            if decision == "FALSE_POSITIVE":
                self._set_source(prof, "SCREEN_CLEARED_REFS", {"refs": [c["ref"] for c in last.candidates if c.get("potential")]})
            self._log(s, a, "SCREENING_REVIEW", "compliance", decision, p, {"note": note})
            if decision == "CONFIRMED":
                # UAPA freeze-and-report: put the whole case on compliance hold and alert
                if app.status in OPEN:
                    self.intake._transition(s, app, "hold", p, "Confirmed sanctions match (UAPA s.51A)")
                emit(s, "screening.confirmed_match", app.id, {"applicant_id": str(a.id), "application_id": str(app.id), "by": p.user_id})
            self._recompute(s, app, a, prof, p)
            return self._present(s, app, a, prof, p)

    def import_watchlist(self, p: Principal, list_name: str, data: bytes, fmt: str) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only admins can update watchlists.")
        try:
            entries = parse_un_xml(data) if fmt == "un_xml" else parse_simple_csv(data, list_name)
        except Exception as exc:
            raise Unprocessable(f"Could not read the list file: {type(exc).__name__}.") from exc
        version = f"{list_name}-{utcnow():%Y%m%d%H%M%S}"
        with self.db.session() as s:
            existing = {w.external_ref: w for w in s.scalars(select(WatchlistEntry).where(WatchlistEntry.list_name == list_name))}
            new_entries: list[Entry] = []
            seen = set()
            for e in entries:
                seen.add(e.ref)
                w = existing.get(e.ref)
                if w is None:
                    s.add(WatchlistEntry(list_name=list_name, external_ref=e.ref, entry_type=e.entry_type, names=e.names,
                                         birth_dates=e.birth, nationality=e.nationality, list_version=version))
                    new_entries.append(e)
                elif w.names != e.names or not w.active:
                    w.names, w.birth_dates, w.nationality, w.active, w.list_version = e.names, e.birth, e.nationality, True, version
                    new_entries.append(e)
            removed = 0
            for ref, w in existing.items():
                if ref not in seen and w.active:
                    w.active, removed = False, removed + 1
        hits = self._delta_screen(p, new_entries)
        return {"list": list_name, "version": version, "entries": len(entries), "new_or_changed": len(new_entries),
                "removed": removed, "existing_customers_flagged": hits}

    def _delta_screen(self, p: Principal, new_entries: list[Entry]) -> int:
        """Screen only the new list entries against an index of open customers: O(k·c)."""
        if not new_entries:
            return 0
        with self.db.session() as s:
            rows = s.execute(select(Applicant, Application).join(Application, Application.id == Applicant.application_id)
                             .where(Application.status.in_(list(OPEN)))).all()
            people = [Entry(str(a.id), "CUSTOMER", "INDIVIDUAL", [a.full_name], [((a.personal or {}).get("date_of_birth") or "")], None)
                      for a, _ in rows if a.full_name]
            idx = NameIndex(people)
            flagged: set[str] = set()
            for e in new_entries:
                for n in e.names:
                    for c in idx.search(n, None):
                        dob = c and next((x for x in people if x.ref == c["ref"]), None)
                        if c["score"] >= 85 and (not e.birth or not dob or not dob.birth[0] or any(
                                b == dob.birth[0] or (len(b) == 4 and dob.birth[0].startswith(b)) for b in e.birth)):
                            flagged.add(c["ref"])
            for aid in flagged:
                app, a, prof = self._ctx(s, p, uuid.UUID(aid), write=False)
                self._screen(s, app, a, prof, p, "LIST_UPDATE")
                self._recompute(s, app, a, prof, p)
            return len(flagged)

    # ------------------------------------------------------------------ staff review
    def review(self, p: Principal, applicant_id: uuid.UUID, decision: str, note: str) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Only underwriters can complete a KYC review.")
        if decision not in ("APPROVE", "REJECT"):
            raise Unprocessable("Decision must be APPROVE or REJECT.")
        with self.db.session() as s:
            app, a, prof = self._ctx(s, p, applicant_id)
            if prof.status != "NEEDS_REVIEW":
                raise Conflict("This applicant's KYC is not waiting for review.")
            if prof.screening in ("POTENTIAL", "CONFIRMED"):
                raise Conflict("Resolve the sanctions screening match first.")
            prof.reviewed_by, prof.review_note = p.user_id, note
            self._log(s, a, "KYC_REVIEW", "underwriter", decision, p, {"note": note})
            self._recompute(s, app, a, prof, p, override=("VERIFIED" if decision == "APPROVE" else "REJECTED"))
            return self._present(s, app, a, prof, p)

    # ------------------------------------------------------------------ status
    def _identity(self, prof: KycProfile, a: Applicant) -> tuple[float, list[str]]:
        src = {k: v for k, v in (prof.sources or {}).items() if isinstance(v, dict) and v.get("name")}
        src["APPLICATION"] = self._application_source(a)
        names = [(k, v["name"]) for k, v in src.items() if v.get("name")]
        issues: list[str] = []
        worst = 100.0
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                sc = name_score(names[i][1], names[j][1])
                if sc < worst:
                    worst = sc
                if sc < 90:
                    issues.append(f"Name differs between {names[i][0].lower().replace('_', ' ')} and {names[j][0].lower().replace('_', ' ')}.")
        dobs = {k: v["dob"] for k, v in src.items() if v.get("dob")}
        conf = worst / 100
        if len(set(dobs.values())) > 1:
            issues.append("Date of birth differs between sources.")
            conf = min(conf, 0.6)
        return round(conf, 3), issues

    def _recompute(self, s, app: Application, a: Applicant, prof: KycProfile, p: Principal, override: str | None = None) -> None:
        old = prof.status
        conf, issues = self._identity(prof, a)
        prof.identity_confidence = conf
        reasons: list[dict[str, Any]] = []
        add = lambda code, msg, aud="all": reasons.append({"code": code, "message": msg, "audience": aud})  # noqa: E731
        src = prof.sources or {}
        pan = src.get("PAN") or {}
        hard_fail = False
        review = False
        if prof.pan_status and prof.pan_status not in VALID_PAN:
            hard_fail = True
            add("PAN_INVALID", "The PAN could not be verified as a valid, active PAN.")
        elif pan.get("aadhaar_link") == "R":
            hard_fail = True
            add("PAN_INOPERATIVE", "This PAN is inoperative because it is not linked to Aadhaar. Link it on the income tax portal and try again.")
        elif prof.pan_status:
            if not pan.get("name_match"):
                review = True
                add("PAN_NAME", "The name does not match the PAN records exactly.")
            if not pan.get("dob_match"):
                review = True
                add("PAN_DOB", "The date of birth does not match the PAN records.")
        for msg in issues:
            review = True
            add("IDENTITY_MISMATCH", msg)
        if prof.face_score is not None:
            if prof.face_score < REVIEW:
                review = True
                add("FACE_NO_MATCH", "The selfie does not match the ID photo.", "staff")
            elif prof.face_score < MATCH:
                review = True
                add("FACE_UNCERTAIN", "The selfie match needs a person to confirm.", "staff")
        if prof.liveness_passed is False:
            review = True
            add("LIVENESS", "The live photo check was not completed as instructed; an officer will review it.")
        if prof.screening == "POTENTIAL":
            review = True
            add("SCREENING", "Name screening needs a compliance review.", "staff")
        if prof.screening == "CONFIRMED":
            hard_fail = True
            add("SCREENING_CONFIRMED", "Confirmed watchlist match. Case on compliance hold.", "staff")

        complete = (prof.mobile_verified_at is not None and prof.pan_status in VALID_PAN and prof.method is not None
                    and prof.liveness_passed is not None and prof.face_score is not None and prof.screening is not None)
        if override:
            status = override
        elif hard_fail:
            status = "FAILED" if prof.screening != "CONFIRMED" else "REJECTED"
        elif review and (complete or any(r["code"] in ("SCREENING", "PAN_NAME", "PAN_DOB") for r in reasons)):
            status = "NEEDS_REVIEW"
        elif complete and conf >= 0.9:
            status = "VERIFIED"
        elif any([prof.mobile_verified_at, prof.pan_status, prof.method, prof.liveness_passed is not None]):
            status = "IN_PROGRESS"
        else:
            status = "NOT_STARTED"
        if prof.reviewed_by and old in ("VERIFIED", "REJECTED") and not override and status == "NEEDS_REVIEW":
            status = old  # a human decision is not undone by re-running the same evidence
        prof.status, prof.reasons = status, reasons
        risk = "HIGH" if (prof.screening == "FALSE_POSITIVE" or (prof.reviewed_by and review)) else "LOW"
        emp = (a.employment or {}).get("employment_type")
        if risk == "LOW" and emp == "SELF_EMPLOYED_BUSINESS":
            risk = "MEDIUM"
        prof.risk_category = risk
        if status == "VERIFIED":
            prof.verified_at = prof.verified_at or utcnow()
            vd = prof.verified_at.date()
            prof.rekyc_due_on = date(vd.year + REKYC_YEARS[risk], vd.month, min(vd.day, 28))
        prof.updated_at = utcnow()
        if status != old:
            emit(s, f"kyc.{status.lower()}", app.id, {"application_id": str(app.id), "applicant_id": str(a.id),
                                                       "status": status, "method": prof.method, "actor": p.user_id})

    # ------------------------------------------------------------------ dev helper
    def dev_otp(self, purpose: str, applicant_id: uuid.UUID) -> str | None:
        if self.settings.env == "prod":
            raise NotFound("Not available.")
        with self.db.session() as s:
            a = s.get(Applicant, applicant_id)
            if a is None:
                raise NotFound("Applicant not found.")
            subject = {"mobile": f"{a.id}:{self.cipher.decrypt(a.mobile_enc) if a.mobile_enc else ''}", "aadhaar": a.aadhaar_ref or "",
                       "ckyc": str(a.id)}.get(purpose)
        return self.otp.dev_last_code(purpose, subject) if subject is not None else None
