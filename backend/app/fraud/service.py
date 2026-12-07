"""Fraud graph: identifier index, links between different people, bounded ring search, EWS score.

index()   rebuild one application's identifier rows: O(k).
assess()  direct links (one batched index probe), ring BFS over strong kinds (one probe per hop,
          hubs not traversed), cross-feature signals, noisy-OR score -> content-addressed snapshot.
flush()   coalesced event recompute; the cases a changed case links to are rescored once.
Staff only (docs/08).
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from app.connectors.models import FinAccount
from app.core.auth import Principal
from app.core.crypto import BlindIndexer, Cipher, mask_mobile, mask_pan
from app.core.db import Database
from app.core.errors import Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.documents.enums import DocStatus
from app.documents.models import Document, DocumentFlag
from app.eligibility.service import EligibilityAssessment
from app.events.outbox import emit
from app.fraud import keys as K
from app.fraud import policy as FP
from app.fraud.models import FraudAssessment, FraudKey, FraudReview
from app.intake.models import Applicant, Application, Consent
from app.property.models import PropertyCheck

TRIGGERS = ("application.submitted", "document.processed", "document.corrected", "document.deleted", "data.aa_fetched", "property.valued",
            "kyc.verified", "kyc.failed", "kyc.review")


def noisy_or(weights: list[int]) -> int:
    p = 1.0
    for w in weights:
        p *= 1 - w / 100
    return round(100 * (1 - p))


def band_of(score: int) -> str:
    return next(b for edge, b in FP.BANDS if score >= edge)


class FraudService:
    def __init__(self, db: Database, cipher: Cipher, indexer: BlindIndexer) -> None:
        self.db, self.cipher, self.indexer = db, cipher, indexer
        self._dirty: dict[str, str] = {}
        self._lock = threading.Lock()

    def _ix(self, value: str, kind: str) -> str:
        return self.indexer.index(value, purpose=f"fraud:{kind.lower()}")

    # ------------------------------------------------------------------ index
    def index(self, s, app: Application) -> list[FraudKey]:
        """Bring the application's identifier rows up to date (diff, so unchanged rows keep their
        first-seen time for the device window). Drafts are not indexed."""
        existing = {(r.kind, r.key, r.applicant_id): r for r in s.scalars(select(FraudKey).where(FraudKey.application_id == app.id))}
        if app.status == "DRAFT":
            for r in existing.values():
                s.delete(r)
            return []
        rows: dict[tuple, FraudKey] = {}

        def add(kind: str, key: str | None, person: str, display: str, applicant_id=None, identity=None) -> None:
            if key and (kind, key, applicant_id) not in rows:
                rows[(kind, key, applicant_id)] = FraudKey(application_id=app.id, applicant_id=applicant_id, kind=kind, key=key,
                                                           person=person, identity=identity, display=display[:80])

        primary_person = None
        persons: dict[uuid.UUID, str] = {}
        for a in app.applicants:
            pers = a.personal or {}
            name, dob = K.person_name(a.full_name), pers.get("date_of_birth")
            identity = self._ix(f"{name}|{dob}", "identity") if name and dob else None
            person = a.pan_hmac or identity or str(a.id)
            persons[a.id] = person
            if a.role == "PRIMARY" or primary_person is None:
                primary_person = person
            if a.pan_hmac:
                add("PAN", a.pan_hmac, person, f"PAN {mask_pan(self.cipher.decrypt(a.pan_enc)) if a.pan_enc else '••••'}", a.id, identity)
            if a.aadhaar_ref:
                add("AADHAAR", self._ix(a.aadhaar_ref, "aadhaar"), person, f"Aadhaar XXXX XXXX {a.aadhaar_last4 or '••••'}", a.id)
            if a.mobile_enc:
                m = K.mobile(self.cipher.decrypt(a.mobile_enc))
                if m:
                    add("MOBILE", self._ix(m, "mobile"), person, f"Mobile {mask_mobile(m)}", a.id)
            e = K.email(pers.get("email"))
            if e:
                add("EMAIL", self._ix(e, "email"), person, f"Email {K.mask_email(e)}", a.id)
            ad = K.address(pers.get("current_address"))
            if ad:
                add("ADDRESS", self._ix(ad, "address"), person, f"Home {K.mask_address(pers['current_address'])}", a.id)
            for acct in s.scalars(select(FinAccount).where(FinAccount.applicant_id == a.id)):
                add("BANK", acct.account_hmac, person, f"Account {acct.masked_number}{' · ' + acct.bank if acct.bank else ''}", a.id)
            for c in s.scalars(select(Consent).where(Consent.applicant_id == a.id, Consent.ip_address.is_not(None))):
                add("DEVICE", self._ix(f"{c.ip_address}|{c.user_agent or ''}", "device"), person,
                    f"Device {K.mask_ip(c.ip_address)} · {K.browser(c.user_agent)}", a.id)
        prop = app.property or {}
        pa = K.address(prop.get("address"))
        if pa and primary_person:
            add("PROPERTY", self._ix(pa, "property"), primary_person, f"Property {K.mask_address(prop['address'])}")
        for d in s.scalars(select(Document).where(Document.application_id == app.id, Document.status != DocStatus.DELETED.value)):
            person = persons.get(d.applicant_id, primary_person) if d.applicant_id else primary_person
            if person:
                kind_label = (d.detected_type or d.checklist_code).replace("_", " ").lower()
                add("DOCUMENT", self._ix(d.upload_sha256, "document"), person, f"Document {kind_label} · {d.upload_sha256[:8]}", d.applicant_id)
        out = []
        for k, new in rows.items():
            old = existing.pop(k, None)
            if old is None:
                s.add(new)
                out.append(new)
            else:
                old.person, old.identity, old.display = new.person, new.identity, new.display
                out.append(old)
        for stale in existing.values():
            s.delete(stale)
        s.flush()
        return out

    # ------------------------------------------------------------------ assess
    def assess(self, app_id: uuid.UUID, trigger: str = "on_demand") -> tuple[FraudAssessment, set[uuid.UUID]]:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None:
                raise NotFound("Application not found.")
            mine = self.index(s, app)
            signals: dict[str, dict[str, Any]] = {}
            case_no: dict[uuid.UUID, str] = {}

            def sig(code: str, evidence: dict[str, Any], weight: int | None = None) -> None:
                w = weight if weight is not None else FP.WEIGHTS[code]
                cur = signals.setdefault(code, {"code": code, "title": FP.TITLES[code], "weight": w, "evidence": []})
                cur["weight"] = max(cur["weight"], w)
                if evidence not in cur["evidence"] and len(cur["evidence"]) < 10:
                    cur["evidence"].append(evidence)

            def cno(aid: uuid.UUID) -> str:
                if aid not in case_no:
                    case_no[aid] = s.scalar(select(Application.case_no).where(Application.id == aid)) or "?"
                return case_no[aid]

            # ---- direct links: one batched probe over all my keys
            by_key: dict[tuple[str, str], list[FraudKey]] = {}
            if mine:
                for r in s.scalars(select(FraudKey).where(FraudKey.key.in_({k.key for k in mine}), FraudKey.application_id != app.id)):
                    by_key.setdefault((r.kind, r.key), []).append(r)
            hubs, linked = [], set()
            cutoff = utcnow() - timedelta(days=FP.DEVICE_WINDOW_DAYS)
            for k in mine:
                others = by_key.get((k.kind, k.key), [])
                if len({o.application_id for o in others}) > FP.HUB_DEGREE:
                    hubs.append({"kind": k.kind, "display": k.display, "applications": len({o.application_id for o in others})})
                    continue
                for o in others:
                    ev = {"kind": k.kind, "display": k.display, "case_no": cno(o.application_id), "application_id": str(o.application_id)}
                    if k.kind == "PAN":
                        if k.identity and o.identity and k.identity != o.identity:
                            sig("PAN_IDENTITY_MISMATCH", ev)
                            linked.add(o.application_id)
                        continue
                    if o.person == k.person:
                        continue  # same person on another of their own applications
                    linked.add(o.application_id)
                    if k.kind == "DEVICE":
                        continue
                    sig(FP.LINK_SIGNAL[k.kind], ev)
                if k.kind == "DEVICE":
                    people = {k.person} | {o.person for o in others if o.created_at >= cutoff}
                    if len(people) >= FP.DEVICE_VELOCITY_PEOPLE:
                        sig("DEVICE_VELOCITY", {"kind": "DEVICE", "display": k.display, "people": len(people), "days": FP.DEVICE_WINDOW_DAYS})

            # ---- Feature 2: near-duplicate documents across applications, tampering flags
            my_docs = {d.id: d for d in s.scalars(select(Document).where(Document.application_id == app.id, Document.status != DocStatus.DELETED.value))}
            if my_docs:
                for f in s.scalars(select(DocumentFlag).where(DocumentFlag.document_id.in_(my_docs))):
                    d = my_docs[f.document_id]
                    label = (d.detected_type or d.checklist_code).replace("_", " ").lower()
                    if f.code == "DOCUMENT_REUSED" and (f.detail or {}).get("other_document_id"):
                        other = s.get(Document, uuid.UUID(f.detail["other_document_id"]))
                        if other is None or other.application_id == app.id:
                            continue
                        mine_p = self._doc_person(s, d)
                        if mine_p and mine_p == self._doc_person(s, other):
                            continue
                        linked.add(other.application_id)
                        sig("DOCUMENT_REUSED", {"kind": "DOCUMENT", "display": f"Document {label} (near-identical)", "case_no": cno(other.application_id),
                                                "application_id": str(other.application_id)})
                    elif f.code in FP.TAMPER_FLAGS and f.severity == "HIGH":
                        sig("DOCUMENT_TAMPERING", {"kind": "DOCUMENT", "display": f"Document {label}", "detail": f.message})

            # ---- Feature 5 and 6 signals
            er = s.scalar(select(EligibilityAssessment).where(EligibilityAssessment.application_id == app.id)
                          .order_by(EligibilityAssessment.created_at.desc()).limit(1))
            if er is not None:
                for fl in er.result.get("flags", []):
                    if fl.get("code") == "INCOME_SHORTFALL":
                        sig("INCOME_OVERSTATED", {"kind": "INCOME", "display": fl.get("applicant", ""), "detail": fl.get("message")})
            pc = s.scalar(select(PropertyCheck).where(PropertyCheck.application_id == app.id, PropertyCheck.check == "INFLATION"))
            if pc is not None and pc.result in ("FLAG", "FAIL"):
                sig("PROPERTY_INFLATION", {"kind": "PROPERTY", "display": "Agreement value", "detail": pc.message})

            # ---- ring: bounded BFS over strong kinds
            ring_apps, edges, ring_keys = self._ring(s, app.id, mine)
            persons = {r.person for r in ring_keys}
            if len(ring_apps) > 1 and len(persons) >= 3:
                w = min(FP.RING_MAX, FP.RING_PER_PERSON * (len(persons) - 2))
                sig("RING", {"kind": "RING", "display": f"{len(ring_apps)} applications, {len(persons)} people", "applications": len(ring_apps)}, w)
            confirmed = self._confirmed(s, ring_apps - {app.id})
            for aid in confirmed:
                sig("LINKED_TO_CONFIRMED_FRAUD", {"kind": "REVIEW", "display": "FCU confirmed fraud", "case_no": cno(aid), "application_id": str(aid)})

            ordered = sorted(signals.values(), key=lambda x: (-x["weight"], x["code"]))
            score = noisy_or([x["weight"] for x in ordered])
            band = band_of(score)
            graph = self._graph(s, app, ring_apps, edges, ring_keys, mine, confirmed, cno, hubs)
            body = {"signals": ordered, "graph": graph, "score": score, "policy": FP.POLICY_VERSION}
            h = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
            last = s.scalar(select(FraudAssessment).where(FraudAssessment.application_id == app.id).order_by(FraudAssessment.created_at.desc()).limit(1))
            neighbours = (linked | ring_apps) - {app.id}
            if last is not None and last.inputs_hash == h:
                return last, neighbours
            if last is not None and trigger == "on_demand":
                trigger = "policy.changed" if last.policy_version != FP.POLICY_VERSION else "inputs.changed"
            row = FraudAssessment(application_id=app.id, inputs_hash=h, policy_version=FP.POLICY_VERSION, trigger=trigger, score=score, band=band,
                                  signals=ordered, graph=graph)
            s.add(row)
            emit(s, "fraud.assessed", app.id, {"application_id": str(app.id), "score": score, "band": band})
            s.flush()
            return row, neighbours

    @staticmethod
    def _doc_person(s, d: Document) -> str | None:
        a = s.get(Applicant, d.applicant_id) if d.applicant_id else s.scalar(
            select(Applicant).where(Applicant.application_id == d.application_id, Applicant.role == "PRIMARY"))
        return (a.pan_hmac or str(a.id)) if a else None

    def _ring(self, s, root: uuid.UUID, mine: list[FraudKey]):
        """BFS app -> key -> app over RING_KINDS, up to MAX_HOPS application hops and
        MAX_RING_APPS applications; keys on more than HUB_DEGREE applications are not followed.
        One batched index probe per hop."""
        visited = {root}
        frontier_keys = [k for k in mine if k.kind in FP.RING_KINDS]
        all_keys: dict[uuid.UUID, FraudKey] = {k.id: k for k in mine}
        edges: set[tuple[uuid.UUID, str, str]] = set()
        for _ in range(FP.MAX_HOPS):
            if not frontier_keys or len(visited) >= FP.MAX_RING_APPS:
                break
            wanted = {(k.kind, k.key) for k in frontier_keys}
            holders: dict[tuple[str, str], list[FraudKey]] = {}
            for r in s.scalars(select(FraudKey).where(FraudKey.key.in_({kk for _, kk in wanted}))):
                if (r.kind, r.key) in wanted:
                    holders.setdefault((r.kind, r.key), []).append(r)
            new_apps: set[uuid.UUID] = set()
            for kk, rows in holders.items():
                apps_ = {r.application_id for r in rows}
                if len(apps_) < 2 or len(apps_) > FP.HUB_DEGREE + 1:
                    continue
                if len({r.person for r in rows}) < 2:
                    continue  # one person on several of their own applications is not a ring
                for r in rows:
                    all_keys[r.id] = r
                    edges.add((r.application_id, kk[0], kk[1]))
                    if r.application_id not in visited:
                        new_apps.add(r.application_id)
            room = FP.MAX_RING_APPS - len(visited)
            new_apps = set(sorted(new_apps)[:room])
            visited |= new_apps
            frontier_keys = list(s.scalars(select(FraudKey).where(FraudKey.application_id.in_(new_apps), FraudKey.kind.in_(FP.RING_KINDS)))) if new_apps else []
            for k in frontier_keys:
                all_keys[k.id] = k
        ring_keys = [k for k in all_keys.values() if k.application_id in visited and (k.application_id, k.kind, k.key) in edges]
        return visited, edges, ring_keys

    @staticmethod
    def _latest_reviews(s, app_ids) -> dict[uuid.UUID, FraudReview]:
        if not app_ids:
            return {}
        out: dict[uuid.UUID, FraudReview] = {}
        for r in s.scalars(select(FraudReview).where(FraudReview.application_id.in_(app_ids)).order_by(FraudReview.created_at)):
            out[r.application_id] = r
        return out

    def _confirmed(self, s, app_ids) -> list[uuid.UUID]:
        return sorted(a for a, r in self._latest_reviews(s, app_ids).items() if r.decision == "CONFIRMED")

    @staticmethod
    def _graph(s, app, ring_apps, edges, ring_keys, mine, confirmed, cno, hubs) -> dict[str, Any]:
        """Nodes and edges for the FCU view: applications, and the shared identifiers that join them."""
        apps = sorted(ring_apps, key=lambda a: (a != app.id, str(a)))[:30]
        status = dict(s.execute(select(Application.id, Application.status).where(Application.id.in_(apps))).all()) if apps else {}
        keep = set(apps)
        key_nodes: dict[str, dict[str, Any]] = {}
        out_edges = []
        for k in sorted(ring_keys, key=lambda x: (x.kind, x.key)):
            if k.application_id not in keep:
                continue
            nid = f"{k.kind}:{k.key[:12]}"
            key_nodes.setdefault(nid, {"id": nid, "type": "identifier", "kind": k.kind, "label": k.display})
            e = {"from": str(k.application_id), "to": nid}
            if e not in out_edges:
                out_edges.append(e)
        nodes = [{"id": str(a), "type": "application", "label": cno(a) if a != app.id else app.case_no, "root": a == app.id,
                  "status": status.get(a), "confirmed": a in confirmed} for a in apps]
        return {"nodes": nodes + list(key_nodes.values())[:50], "edges": out_edges[:120], "applications": len(ring_apps),
                "identifiers_indexed": len(mine), "hubs": hubs}

    # ------------------------------------------------------------------ API
    @staticmethod
    def _staff(p: Principal) -> None:
        if not p.is_staff:
            raise Forbidden("Fraud checks are available to staff only.")

    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        self._staff(p)
        row, _ = self.assess(app_id)
        with self.db.session() as s:
            return self._present(s, row)

    def _present(self, s, row: FraudAssessment) -> dict[str, Any]:
        rev = self._latest_reviews(s, [row.application_id]).get(row.application_id)
        review = None
        status = "NONE" if row.band == "LOW" else "OPEN"
        if rev is not None:
            reviewed = s.get(FraudAssessment, rev.assessment_id)
            same = reviewed is not None and (reviewed.id == row.id or (
                {x["code"] for x in row.signals} <= {x["code"] for x in reviewed.signals} and row.score <= reviewed.score))
            status = rev.decision if rev.decision == "CONFIRMED" or same else "REOPENED"
            review = {"decision": rev.decision, "note": rev.note, "reviewer": rev.reviewer, "at": rev.created_at.isoformat(),
                      "score_at_review": reviewed.score if reviewed else None}
        return {"assessment_id": str(row.id), "created_at": row.created_at.isoformat(), "trigger": row.trigger, "policy_version": row.policy_version,
                "score": row.score, "band": row.band, "action": FP.ACTION[row.band], "signals": row.signals, "graph": row.graph,
                "review_status": status, "review": review}

    def review(self, p: Principal, app_id: uuid.UUID, decision: str, note: str) -> dict[str, Any]:
        self._staff(p)
        if decision not in FP.REVIEW_DECISIONS:
            raise Unprocessable("Decision must be CLEARED or CONFIRMED.")
        if len((note or "").strip()) < 10:
            raise Unprocessable("Write a note of at least 10 characters explaining the decision.")
        row, neighbours = self.assess(app_id)
        with self.db.session() as s:
            s.add(FraudReview(application_id=app_id, assessment_id=row.id, decision=decision, note=note.strip()[:1000], reviewer=p.user_id))
            if decision == "CONFIRMED":
                emit(s, "fraud.confirmed", app_id, {"application_id": str(app_id), "by": p.user_id, "score": row.score})
        if decision == "CONFIRMED":
            for other in neighbours:  # linked cases learn about the confirmed fraud now
                self.assess(other, "fraud.confirmed")
        with self.db.session() as s:
            return self._present(s, s.get(FraudAssessment, row.id))

    def alerts(self, p: Principal, bands: tuple[str, ...] = ("HIGH", "MEDIUM"), limit: int = 100) -> list[dict[str, Any]]:
        self._staff(p)
        with self.db.session() as s:
            latest = select(FraudAssessment.application_id, func.max(FraudAssessment.created_at).label("at")).group_by(FraudAssessment.application_id).subquery()
            rows = s.execute(select(FraudAssessment, Application.case_no, Application.primary_name).join(
                latest, (latest.c.application_id == FraudAssessment.application_id) & (latest.c.at == FraudAssessment.created_at))
                .join(Application, Application.id == FraudAssessment.application_id)
                .where(FraudAssessment.band.in_(bands)).order_by(FraudAssessment.score.desc(), FraudAssessment.created_at.desc()).limit(limit)).all()
            out = []
            for fa, case, name in rows:
                pres = self._present(s, fa)
                out.append({"application_id": str(fa.application_id), "case_no": case, "name": name, "score": fa.score, "band": fa.band,
                            "signals": [x["title"] for x in fa.signals[:3]], "review_status": pres["review_status"], "at": fa.created_at.isoformat()})
            return out

    def history(self, p: Principal, app_id: uuid.UUID) -> list[dict[str, Any]]:
        self._staff(p)
        with self.db.session() as s:
            rows = s.scalars(select(FraudAssessment).where(FraudAssessment.application_id == app_id).order_by(FraudAssessment.created_at.desc()).limit(50)).all()
            return [{"id": str(r.id), "created_at": r.created_at.isoformat(), "trigger": r.trigger, "score": r.score, "band": r.band,
                     "signals": [x["code"] for x in r.signals]} for r in rows]

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty[app_id] = event["topic"]

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, {}
        done: set[uuid.UUID] = set()
        second: set[uuid.UUID] = set()
        for app_id, topic in dirty.items():
            aid = uuid.UUID(app_id)
            try:
                _, neighbours = self.assess(aid, trigger=topic)
            except NotFound:
                continue
            done.add(aid)
            second |= neighbours
        for aid in second - done:  # one round only: the older case learns about the new link
            try:
                self.assess(aid, trigger="linked.case_changed")
            except NotFound:
                pass
        return len(done)
