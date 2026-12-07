"""Decision passports: built once per decision, Merkle-rooted, Ed25519-signed, hash-chained;
verifiable from the document alone; replayable against the stored inputs (docs/12)."""

from __future__ import annotations

import threading
import uuid
from typing import Any

from sqlalchemy import func, select

from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import Forbidden, NotFound
from app.core.time import utcnow
from app.decision.models import CreditDecision
from app.events.outbox import emit
from app.intake.models import Application
from app.passport import merkle as M
from app.passport import replay as RP
from app.passport import sections as SEC
from app.passport import signing as SG
from app.passport.models import DecisionPassport

FORMAT = "nirnay-passport-v1"


def _leaf(sec: dict[str, Any]) -> bytes:
    return M.leaf_hash({"name": sec["name"], "audience": sec["audience"], "data": sec["data"]})


class PassportService:
    def __init__(self, db: Database, signer: SG.Signer) -> None:
        self.db, self.signer = db, signer
        self._dirty: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ build (once per decision)
    def build(self, app_id: uuid.UUID) -> DecisionPassport | None:
        with self.db.session() as s:
            existing = s.scalar(select(DecisionPassport).where(DecisionPassport.application_id == app_id))
            if existing is not None:
                return existing
            app = s.get(Application, app_id)
            dec = s.scalar(select(CreditDecision).where(CreditDecision.application_id == app_id))
            if app is None or dec is None:
                return None
            secs = SEC.build(s, app, dec)
            leaves = [_leaf(x) for x in secs]
            root = M.root(leaves)
            last = s.scalar(select(DecisionPassport).order_by(DecisionPassport.seq.desc()).limit(1))
            seq = (last.seq + 1) if last else 1
            prev = bytes.fromhex(last.chain_hash) if last else M.ZERO
            chain = M.chain(prev, root, seq)
            signed_at = utcnow().isoformat()
            sig = self.signer.sign(SG.message(root.hex(), seq, prev.hex(), signed_at))
            row = DecisionPassport(application_id=app_id, decision_id=dec.id, seq=seq, sections=secs, leaf_hashes=[x.hex() for x in leaves],
                                   root=root.hex(), prev_chain_hash=prev.hex(), chain_hash=chain.hex(), signature=sig, key_id=self.signer.key_id,
                                   signed_at=signed_at)
            s.add(row)
            emit(s, "passport.issued", app_id, {"application_id": str(app_id), "seq": seq, "root": root.hex()})
            s.flush()
            return row

    # ------------------------------------------------------------------ documents
    def document(self, row: DecisionPassport, case_no: str, public_only: bool) -> dict[str, Any]:
        leaves = [bytes.fromhex(h) for h in row.leaf_hashes]
        out = []
        for i, sec in enumerate(row.sections):
            if public_only and sec["audience"] != "PUBLIC":
                continue
            out.append({"index": i, **sec, "leaf_hash": row.leaf_hashes[i], "proof": [p.hex() for p in M.proof(leaves, i)]})
        return {"format": FORMAT, "passport_id": str(row.id), "case_no": case_no, "seq": row.seq, "signed_at": row.signed_at, "root": row.root,
                "prev_chain_hash": row.prev_chain_hash, "chain_hash": row.chain_hash, "signature": row.signature, "key_id": row.key_id,
                "public_key": self.signer.public_b64, "leaf_count": len(row.leaf_hashes), "disclosed": "PUBLIC" if public_only else "ALL",
                "sections": out}

    def get(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        with self.db.session() as s:
            app = s.get(Application, app_id)
            if app is None or (not p.is_staff and app.owner_id != p.user_id):
                raise NotFound("Application not found.")
            case_no = app.case_no
        row = self.build(app_id)
        if row is None:
            raise NotFound("No decision has been taken on this application yet.")
        return self.document(row, case_no, public_only=not p.is_staff)

    @staticmethod
    def verify_document(doc: dict[str, Any], trusted_public_key: str | None = None) -> dict[str, Any]:
        """Stateless check of an exported passport: needs nothing but the document (and, ideally,
        the lender's published key). O(k log n) for k disclosed sections."""
        checks = []
        try:
            root = bytes.fromhex(doc["root"])
            n = int(doc["leaf_count"])
            for sec in doc["sections"]:
                lh = _leaf(sec)
                ok_leaf = lh.hex() == sec["leaf_hash"]
                ok_proof = M.verify(lh, int(sec["index"]), n, [bytes.fromhex(x) for x in sec["proof"]], root)
                checks.append({"check": f"section {sec['name']}", "ok": ok_leaf and ok_proof,
                               "detail": "content matches its hash and is included under the signed root" if ok_leaf and ok_proof
                               else ("content was changed" if not ok_leaf else "not included under the root")})
            key = doc["public_key"]
            if trusted_public_key is not None:
                checks.append({"check": "signing key", "ok": key == trusted_public_key, "detail": "the lender's published key" if key == trusted_public_key
                               else "signed with a key that is not the lender's"})
            ok_sig = SG.verify(key, SG.message(doc["root"], int(doc["seq"]), doc["prev_chain_hash"], doc["signed_at"]), doc["signature"])
            checks.append({"check": "signature", "ok": ok_sig, "detail": "Ed25519 signature over the root is valid" if ok_sig else "signature invalid"})
            ok_chain = M.chain(bytes.fromhex(doc["prev_chain_hash"]), root, int(doc["seq"])).hex() == doc["chain_hash"]
            checks.append({"check": "ledger link", "ok": ok_chain, "detail": "chain hash = H(previous ‖ root ‖ seq)" if ok_chain else "chain hash does not match"})
        except (KeyError, ValueError, TypeError) as e:
            checks.append({"check": "format", "ok": False, "detail": f"malformed passport: {e}"})
        return {"valid": all(c["ok"] for c in checks) and bool(checks), "checks": checks}

    def verify_stored(self, p: Principal, app_id: uuid.UUID) -> dict[str, Any]:
        """Staff: integrity of the stored passport, its link to the previous one, and an engine replay."""
        if not p.is_staff:
            raise Forbidden("Staff only.")
        row = self.build(app_id)
        if row is None:
            raise NotFound("No decision has been taken on this application yet.")
        with self.db.session() as s:
            app = s.get(Application, app_id)
            doc = self.document(row, app.case_no, public_only=False)
            result = self.verify_document(doc, self.signer.public_b64)
            stored_leaves = [bytes.fromhex(h) for h in row.leaf_hashes]
            result["checks"].append({"check": "root", "ok": M.root(stored_leaves).hex() == row.root, "detail": "Merkle root recomputed from all sections"})
            prev = s.scalar(select(DecisionPassport).where(DecisionPassport.seq == row.seq - 1)) if row.seq > 1 else None
            ok_prev = (prev.chain_hash if prev else M.ZERO.hex()) == row.prev_chain_hash
            result["checks"].append({"check": "previous passport", "ok": ok_prev,
                                     "detail": f"links to passport #{row.seq - 1}" if row.seq > 1 else "first passport in the ledger"})
            dec = s.get(CreditDecision, row.decision_id)
            result["replay"] = RP.replay(s, dec)
            result["valid"] = all(c["ok"] for c in result["checks"])
            result["replay_ok"] = all(r["status"] in ("MATCH", "NOT_AVAILABLE") for r in result["replay"])
            return result

    def ledger(self, p: Principal, verify: bool = False) -> dict[str, Any]:
        if not p.is_staff:
            raise Forbidden("Staff only.")
        with self.db.session() as s:
            head = s.scalar(select(DecisionPassport).order_by(DecisionPassport.seq.desc()).limit(1))
            n = s.scalar(select(func.count()).select_from(DecisionPassport))
            out: dict[str, Any] = {"count": n, "head_seq": head.seq if head else 0, "head_chain_hash": head.chain_hash if head else M.ZERO.hex(),
                                   "key_id": self.signer.key_id}
            if verify:  # walk the whole chain: O(N)
                prev, broken = M.ZERO, None
                for r in s.scalars(select(DecisionPassport).order_by(DecisionPassport.seq)):
                    ok = (r.prev_chain_hash == prev.hex() and M.root([bytes.fromhex(h) for h in r.leaf_hashes]).hex() == r.root
                          and [_leaf(x).hex() for x in r.sections] == r.leaf_hashes
                          and M.chain(prev, bytes.fromhex(r.root), r.seq).hex() == r.chain_hash)
                    if not ok:
                        broken = r.seq
                        break
                    prev = bytes.fromhex(r.chain_hash)
                out.update({"verified": broken is None, "broken_at_seq": broken})
            return out

    def public_key(self) -> dict[str, str]:
        return {"algorithm": "Ed25519", "public_key": self.signer.public_b64, "key_id": self.signer.key_id, "format": FORMAT}

    # ------------------------------------------------------------------ events
    def on_event(self, event: dict[str, Any]) -> None:
        app_id = (event.get("payload") or {}).get("application_id") or event.get("aggregate_id")
        if app_id:
            with self._lock:
                self._dirty.add(app_id)

    def flush(self) -> int:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        n = 0
        for app_id in dirty:
            if self.build(uuid.UUID(app_id)) is not None:
                n += 1
        return n
