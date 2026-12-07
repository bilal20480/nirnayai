"""Saathi: grounded answers from the borrower-facing views of every feature, in English or Hindi; staff case
briefs; hand-off to a person; event notifications (exactly once); conversation log; optional Claude
fallback for questions the engine does not recognise (off by default) — docs/17."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.auth import Principal
from app.core.db import Database
from app.core.errors import ApiError, Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.eligibility.engine import rs
from app.intake import policy as IP
from app.intake.models import Application
from app.intake.precheck import emi
from app.offers import engine as OE
from app.saathi import nlu
from app.saathi.models import Notification, SaathiMessage
from app.workbench.models import CaseNote, WorkItem, WorkTask

log = logging.getLogger("nirnay.saathi")
OPEN = ("SUBMITTED", "IN_PROCESSING", "ON_HOLD")
RETENTION_DAYS = 90
LLM_MODEL = "claude-opus-5-5"

STATUS_TEXT = {
    "DRAFT": ("Your application is a draft. Finish the remaining sections and submit it.", "आपका आवेदन अभी ड्राफ्ट है। बाकी जानकारी भरकर जमा करें।"),
    "SUBMITTED": ("Your application is submitted and waiting for our team to start.", "आपका आवेदन जमा हो गया है और हमारी टीम जल्द काम शुरू करेगी।"),
    "IN_PROCESSING": ("Our team is reviewing your application.", "हमारी टीम आपके आवेदन की जाँच कर रही है।"),
    "ON_HOLD": ("Your application is on hold for a compliance check. We will contact you.", "अनुपालन जाँच के कारण आपका आवेदन रुका हुआ है। हम आपसे संपर्क करेंगे।"),
    "APPROVED": ("Your loan is approved. Choose your terms in the offer and accept it.", "आपका लोन मंजूर हो गया है। प्रस्ताव में अपनी शर्तें चुनें और स्वीकार करें।"),
    "SANCTIONED": ("Your loan is sanctioned and the sanction letter is signed.", "आपका लोन स्वीकृत है और स्वीकृति पत्र पर हस्ताक्षर हो गए हैं।"),
    "DECLINED": ("We could not approve this application.", "हम इस आवेदन को मंजूर नहीं कर सके।"),
    "WITHDRAWN": ("This application was withdrawn.", "यह आवेदन वापस ले लिया गया था।"),
    "EXPIRED": ("This application has expired.", "यह आवेदन समाप्त हो गया है।"),
}
HELP = ("I can tell you your application status, what to do next, pending documents and questions from our team, how much you "
        "may be eligible for, EMIs for any amount, your offer, the sanction letter and how to sign it, charges, how to cancel, "
        "and how to reach a person.",
        "मैं बता सकता हूँ: आवेदन की स्थिति, आगे क्या करना है, बाकी दस्तावेज़ और हमारी टीम के सवाल, कितना लोन मिल सकता है, "
        "किसी भी राशि की EMI, आपका प्रस्ताव, स्वीकृति पत्र और हस्ताक्षर, शुल्क, रद्द करने का तरीका, और किसी व्यक्ति से बात कैसे करें।")
SUGGEST = {"en": ["What is my status?", "What should I do next?", "Which documents are pending?", "EMI for 40 lakh over 20 years"],
           "hi": ["मेरे आवेदन की स्थिति?", "आगे क्या करना है?", "कौन से दस्तावेज़ बाकी हैं?", "40 लाख 20 साल की EMI"]}
LLM_SYSTEM = ("You are Saathi, the loan companion of a housing finance company in India. Answer the borrower's question using ONLY "
              "the facts in <facts>. If the facts do not contain the answer, say you do not know and offer to connect them to a "
              "person. Never guess amounts, rates or dates. Never give investment or legal advice. Reply in {lang}, in two to four "
              "short sentences, plain words, no markdown.")


@dataclass
class Reply:
    intent: str
    lang: str
    text: str
    cards: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, str]] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    source: str = "ENGINE"


def _t(lang: str, en: str, hi: str) -> str:
    return hi if lang == "hi" else en


class SaathiService:
    def __init__(self, db: Database, c: Any, llm_enabled: bool = False) -> None:
        self.db, self.c, self.llm_enabled = db, c, llm_enabled
        self._queue: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ conversation
    def _application(self, p: Principal, app_id: uuid.UUID | None) -> Application | None:
        with self.db.session() as s:
            if app_id is not None:
                app = s.get(Application, app_id)
                if app is None or (not p.is_staff and app.owner_id != p.user_id):
                    raise NotFound("Application not found.")
                s.expunge(app)
                return app
            if p.is_staff:
                return None
            # the application that matters most: the latest one that is live (in review, approved or sanctioned);
            # otherwise the latest of any status (a fresh draft must not hide a sanctioned loan)
            live = ("SANCTIONED", "APPROVED", "IN_PROCESSING", "SUBMITTED", "ON_HOLD")
            app = s.scalar(select(Application).where(Application.owner_id == p.user_id, Application.status.in_(live))
                           .order_by(Application.updated_at.desc()).limit(1)) or s.scalar(
                select(Application).where(Application.owner_id == p.user_id).order_by(Application.created_at.desc()).limit(1))
            if app is not None:
                s.expunge(app)
            return app

    def ask(self, p: Principal, text: str, app_id: uuid.UUID | None = None, lang: str | None = None) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise Unprocessable("Type a question.")
        if len(text) > 500:
            raise Unprocessable("Keep the question under 500 characters.")
        parsed = nlu.classify(text, staff=p.is_staff)
        lg = lang if lang in ("en", "hi") else parsed.lang
        app = self._application(p, app_id)
        try:
            reply = self._answer(p, parsed, lg, app, text)
        except NotFound:
            reply = Reply(parsed.intent, lg, _t(lg, "I could not find that for your application yet.", "आपके आवेदन में यह जानकारी अभी उपलब्ध नहीं है।"))
        if not reply.suggestions:
            reply.suggestions = SUGGEST[lg][:3]
        with self.db.session() as s:
            s.add(SaathiMessage(user_id=p.user_id, role=p.role.value, application_id=app.id if app else None, question=text[:500],
                                intent=reply.intent, lang=reply.lang, answer=reply.text[:4000], source=reply.source,
                                facts=json.loads(json.dumps(reply.facts, default=str))))
        return {"intent": reply.intent, "lang": reply.lang, "text": reply.text, "cards": reply.cards, "actions": reply.actions,
                "suggestions": reply.suggestions, "source": reply.source, "application_id": str(app.id) if app else None,
                "case_no": app.case_no if app else None, "understood": {"score": parsed.score, "corrected": parsed.corrected}}

    def _answer(self, p: Principal, parsed: nlu.Parsed, lg: str, app: Application | None, text: str) -> Reply:
        i = parsed.intent
        if i == "GREETING":
            return Reply(i, lg, _t(lg, "Hello! I am Saathi, your loan companion. ", "नमस्ते! मैं साथी हूँ, आपका लोन सहायक। ") + HELP[lg == "hi"])
        if i == "HELP":
            return Reply(i, lg, HELP[lg == "hi"])
        if i == "EMI":
            return self._emi(parsed, lg, app)
        if i in nlu.STAFF_INTENTS:
            if not p.is_staff:
                raise Forbidden("Staff only.")
            if app is None:
                return Reply(i, lg, "Open a case first, or ask from the case page, and I will brief you on it.")
            return self._brief(p, app, i)
        if i == "GRIEVANCE":
            return self._grievance(p, lg, app)
        if app is None:
            if i == "UNKNOWN":
                return Reply(i, lg, HELP[lg == "hi"])
            return Reply(i, lg, _t(lg, "You do not have an application yet. Start one from 'My applications' and I will guide you.",
                                   "आपका अभी कोई आवेदन नहीं है। 'My applications' से शुरू करें, मैं मदद करूँगा।"),
                         actions=[{"label": _t(lg, "Start an application", "आवेदन शुरू करें"), "href": "/my"}])
        handler = {"STATUS": self._status, "NEXT_STEPS": self._next, "DOCUMENTS": self._documents, "QUERIES": self._queries,
                   "ELIGIBILITY": self._eligibility, "DECISION": self._decision, "DECLINE_REASONS": self._decision, "OFFER": self._offer,
                   "SANCTION": self._sanction, "COOLING_OFF": self._cooling_off, "RATE": self._rate, "HUMAN": self._human,
                   "PRIVACY": self._privacy}.get(i)
        if handler is not None:
            r = handler(p, lg, app) if i != "HUMAN" else self._human(p, lg, app, text)
            r.intent = i
            return r
        return self._unknown(p, lg, app, text)

    # ------------------------------------------------------------------ grounded answers
    def _link(self, app: Application, lg: str, label_en: str, label_hi: str, frag: str = "") -> dict[str, str]:
        return {"label": _t(lg, label_en, label_hi), "href": f"/applications/{app.id}{frag}"}

    def _status(self, p, lg, app) -> Reply:
        v = self.c.intake.get(p, app.id)
        en, hi = STATUS_TEXT.get(v["status"], (v["status"], v["status"]))
        text = _t(lg, f"{v['case_no']}: {en}", f"{v['case_no']}: {hi}")
        nxt = self._next(p, lg, app)
        extra = nxt.text if nxt.text and v["status"] not in ("DRAFT", "DECLINED", "WITHDRAWN", "EXPIRED") else ""
        return Reply("STATUS", lg, text + (" " + extra if extra else ""), cards=nxt.cards,
                     actions=[self._link(app, lg, "Open my application", "मेरा आवेदन खोलें")], facts={"status": v["status"], **nxt.facts})

    def _next(self, p, lg, app) -> Reply:
        """The one or two things that move the case forward now, from live data."""
        steps: list[str] = []
        facts: dict[str, Any] = {"status": app.status}
        if app.status == "DRAFT":
            steps.append(_t(lg, "Complete and submit the application.", "आवेदन पूरा करके जमा करें।"))
        if app.status in OPEN:
            queries = [t for t in self.c.workbench.tasks(p, app.id) if t["status"] == "OPEN"]
            if queries:
                facts["open_queries"] = len(queries)
                steps.append(_t(lg, f"Reply to {len(queries)} question(s) from our team: “{queries[0]['title']}”.",
                                f"हमारी टीम के {len(queries)} सवाल का जवाब दें: “{queries[0]['title']}”।"))
            prog = self.c.documents.progress(p, app.id)
            pending = [x for x in prog["items"] if x["status"] in ("PENDING", "ACTION_NEEDED", "INCOMPLETE")]
            facts["documents_pending"] = len(pending)
            if pending:
                names = ", ".join(x["label"] for x in pending[:3])
                steps.append(_t(lg, f"Upload {len(pending)} pending document(s): {names}.", f"{len(pending)} दस्तावेज़ अपलोड करें: {names}।"))
            if not steps:
                steps.append(_t(lg, "Nothing is needed from you right now; we will message you here when there is.",
                                "अभी आपसे कुछ नहीं चाहिए; ज़रूरत होने पर हम यहीं संदेश भेजेंगे।"))
        if app.status == "APPROVED":
            try:
                o = self.c.offers.view(p, app.id)
                if o["status"] == "OPEN":
                    steps.append(_t(lg, f"Choose your terms and accept the offer before {o['valid_until'][:10]}.",
                                    f"{o['valid_until'][:10]} से पहले शर्तें चुनकर प्रस्ताव स्वीकार करें।"))
                elif o["status"] == "ACCEPTED":
                    steps.append(_t(lg, "Read the Key Facts Statement and sign the sanction letter with the code we send to your mobile.",
                                    "मुख्य तथ्य विवरण (KFS) पढ़ें और मोबाइल पर आए कोड से स्वीकृति पत्र पर हस्ताक्षर करें।"))
            except NotFound:
                pass
        if app.status == "SANCTIONED":
            sv = self.c.sanction.view(p, app.id)
            if sv.get("can_exit"):
                steps.append(_t(lg, f"Nothing else is needed. You can still exit without charges until {sv['cooling_off_until'][:10]}.",
                                f"और कुछ नहीं चाहिए। {sv['cooling_off_until'][:10]} तक आप बिना शुल्क लोन रद्द कर सकते हैं।"))
        text = " ".join(steps)
        return Reply("NEXT_STEPS", lg, text or STATUS_TEXT.get(app.status, ("", ""))[lg == "hi"], facts=facts,
                     actions=[self._link(app, lg, "Open my application", "मेरा आवेदन खोलें")])

    def _documents(self, p, lg, app) -> Reply:
        if app.status == "DRAFT" or not app.checklist:
            return Reply("DOCUMENTS", lg, _t(lg, "Your document list is ready once you submit the application.", "आवेदन जमा करने के बाद दस्तावेज़ सूची बनेगी।"))
        prog = self.c.documents.progress(p, app.id)
        rows = [{"label": x["label"] + (f" ({x['applicant_name']})" if x.get("applicant_name") else ""), "value": x["status"].replace("_", " ").lower()} for x in prog["items"]]
        pending = [x for x in prog["items"] if x["status"] != "VERIFIED"]
        text = _t(lg, f"{prog['verified']} of {prog['total']} documents are verified." + (f" Still needed: {', '.join(x['label'] for x in pending[:4])}." if pending else " All done."),
                  f"{prog['total']} में से {prog['verified']} दस्तावेज़ सत्यापित हैं।" + (f" अभी चाहिए: {', '.join(x['label'] for x in pending[:4])}।" if pending else " सब पूरे हैं।"))
        return Reply("DOCUMENTS", lg, text, cards=[{"title": _t(lg, "Documents", "दस्तावेज़"), "rows": rows}],
                     actions=[self._link(app, lg, "Upload documents", "दस्तावेज़ अपलोड करें")], facts={"verified": prog["verified"], "total": prog["total"]})

    def _queries(self, p, lg, app) -> Reply:
        qs = self.c.workbench.tasks(p, app.id) if app.status != "DRAFT" else []
        open_ = [q for q in qs if q["status"] == "OPEN"]
        if not open_:
            return Reply("QUERIES", lg, _t(lg, "There are no open questions from our team.", "हमारी टीम का कोई सवाल बाकी नहीं है।"), facts={"open": 0})
        rows = [{"label": q["title"], "value": _t(lg, f"reply by {q['due_at'][:10]}", f"{q['due_at'][:10]} तक जवाब दें") if q.get("due_at") else ""} for q in open_]
        return Reply("QUERIES", lg, _t(lg, f"Our team asked {len(open_)} question(s). Reply on your application page; your case waits for your answer.",
                                       f"हमारी टीम ने {len(open_)} सवाल पूछे हैं। आवेदन पेज पर जवाब दें; जवाब तक मामला रुका रहेगा।"),
                     cards=[{"title": _t(lg, "Questions from our team", "हमारी टीम के सवाल"), "rows": rows}],
                     actions=[self._link(app, lg, "Reply now", "अभी जवाब दें")], facts={"open": len(open_)})

    def _eligibility(self, p, lg, app) -> Reply:
        if app.status == "DRAFT":
            pc = self.c.intake.precheck(p, app.id)
            return Reply("ELIGIBILITY", lg, _t(lg, "Submit the application for a full assessment. The indicative pre-check is on the review page.",
                                               "पूरे आकलन के लिए आवेदन जमा करें। अनुमानित जाँच समीक्षा पेज पर है।"), facts={"precheck": pc.get("outcome")})
        e = self.c.eligibility.get(p, app.id)
        text = _t(lg, f"Based on the information verified so far, you may be eligible for up to {rs(e['eligible'])}. For the {rs(e['requested'])} you asked, "
                      f"the EMI would be about {rs(e['emi_at_offer'])} over {e['tenure_months'] // 12} years at {e['rate_pa']}% (indicative). "
                      f"The limit comes from {e['binding_label']}. This is not a sanction; it updates as documents are verified.",
                  f"अब तक सत्यापित जानकारी के आधार पर आप {rs(e['eligible'])} तक के पात्र हो सकते हैं। {rs(e['requested'])} के लिए EMI लगभग "
                  f"{rs(e['emi_at_offer'])} होगी ({e['tenure_months'] // 12} साल, {e['rate_pa']}%, अनुमानित)। यह स्वीकृति नहीं है; दस्तावेज़ सत्यापन के साथ बदल सकता है।")
        return Reply("ELIGIBILITY", lg, text, facts={k: e.get(k) for k in ("outcome", "eligible", "offer", "emi_at_offer", "rate_pa", "tenure_months")})

    def _emi(self, parsed: nlu.Parsed, lg: str, app: Application | None) -> Reply:
        ent = parsed.entities
        amount = ent.get("amount") or (int((app.amount_paise or 0) / 100) if app and app.amount_paise else None)
        months = ent.get("tenure_months") or (app.tenure_months if app and app.tenure_months else 240)
        rate = ent.get("rate_pa") or IP.PRODUCT_LIMITS[IP.Product(app.product if app else "HOME_LOAN")].indicative_rate_pa
        if not amount:
            return Reply("EMI", lg, _t(lg, "Tell me the amount and tenure, for example “EMI for 40 lakh over 20 years”.",
                                       "राशि और अवधि बताइए, जैसे “40 लाख 20 साल की EMI”।"))
        if not (12 <= int(months) <= 480) or not (Decimal("1") <= Decimal(rate) <= Decimal("30")):
            return Reply("EMI", lg, _t(lg, "Tenure must be 1 to 40 years and the rate between 1% and 30%.", "अवधि 1 से 40 साल और दर 1% से 30% के बीच होनी चाहिए।"))
        paise = int(amount) * 100
        e = emi(paise, Decimal(rate), int(months))
        fee, gst = OE.fees(paise)
        apr = OE.apr(paise - fee - gst, e, int(months))
        total_interest = e * int(months) - paise
        text = _t(lg, f"For {rs(paise)} over {int(months) // 12} years{'' if int(months) % 12 == 0 else f' {int(months) % 12} months'} at {Decimal(rate)}% p.a., "
                      f"the EMI is about {rs(e)}. Total interest {rs(total_interest)}; with the processing fee the APR is about {apr}%.",
                  f"{rs(paise)} पर {int(months) // 12} साल और {Decimal(rate)}% सालाना दर से EMI लगभग {rs(e)} होगी। कुल ब्याज {rs(total_interest)}; "
                  f"प्रोसेसिंग शुल्क सहित APR लगभग {apr}%।")
        return Reply("EMI", lg, text, cards=[{"title": "EMI", "rows": [{"label": _t(lg, "EMI", "EMI"), "value": rs(e)},
                                                                        {"label": _t(lg, "Total interest", "कुल ब्याज"), "value": rs(total_interest)},
                                                                        {"label": "APR", "value": f"{apr}%"}]}],
                     facts={"amount": paise, "months": int(months), "rate": str(rate), "emi": e, "apr": str(apr)})

    def _decision(self, p, lg, app) -> Reply:
        v = self.c.decision.view(p, app.id)
        d = v.get("decision")
        if d is None:
            return Reply("DECISION", lg, _t(lg, "No decision yet. " + STATUS_TEXT.get(app.status, ("", ""))[0], "अभी कोई फैसला नहीं हुआ है। " + STATUS_TEXT.get(app.status, ("", ""))[1]))
        if d["outcome"] == "APPROVED":
            return Reply("DECISION", lg, _t(lg, f"Approved: {rs(d['amount'])} for {d['tenure_months'] // 12} years at {d['rate_pa']}%, EMI {rs(d['emi'])}.",
                                            f"मंजूर: {rs(d['amount'])}, {d['tenure_months'] // 12} साल, {d['rate_pa']}% दर, EMI {rs(d['emi'])}।"),
                         actions=[self._link(app, lg, "See my offer", "मेरा प्रस्ताव देखें")], facts={"outcome": "APPROVED"})
        reasons = d.get("reasons") or []
        text = _t(lg, "We could not approve this application. The main reasons: " + " ".join(reasons),
                  "हम यह आवेदन मंजूर नहीं कर सके। मुख्य कारण: " + " ".join(reasons))
        if d.get("bureau_notice"):
            text += " " + d["bureau_notice"]["text"]
        return Reply("DECLINE_REASONS", lg, text, facts={"outcome": "DECLINED", "reasons": len(reasons)})

    def _offer(self, p, lg, app) -> Reply:
        o = self.c.offers.view(p, app.id)
        rows = [{"label": x["label"], "value": f"{rs(x['emi'])}/{_t(lg, 'month', 'माह')} · {x['tenure_months'] // 12} {_t(lg, 'yr', 'साल')} · APR {x['apr']}%"} for x in o["options"][:5]]
        head = (_t(lg, f"We can lend {rs(o['sanctioned'])} (you asked for {rs(o['requested'])}). ", f"हम {rs(o['sanctioned'])} दे सकते हैं (आपने {rs(o['requested'])} माँगा था)। ")
                if o["counter_offer"] else "")
        tail = {"OPEN": _t(lg, f"Choose one option and accept by {o['valid_until'][:10]}.", f"{o['valid_until'][:10]} तक एक विकल्प चुनकर स्वीकार करें।"),
                "ACCEPTED": _t(lg, "You have accepted an option.", "आपने एक विकल्प स्वीकार कर लिया है।"),
                "DECLINED": _t(lg, "You declined this offer.", "आपने यह प्रस्ताव अस्वीकार किया।"),
                "EXPIRED": _t(lg, "This offer has expired.", "यह प्रस्ताव समाप्त हो गया है।")}[o["status"]]
        return Reply("OFFER", lg, head + tail, cards=[{"title": _t(lg, "Your options", "आपके विकल्प"), "rows": rows}],
                     actions=[self._link(app, lg, "Open the offer", "प्रस्ताव खोलें")], facts={"status": o["status"], "options": len(o["options"])})

    def _sanction(self, p, lg, app) -> Reply:
        sv = self.c.sanction.view(p, app.id)
        a = sv["document"]["kfs"]["part_a"]
        if sv["status"] == "ISSUED":
            text = _t(lg, f"Your sanction letter and Key Facts Statement are ready: {rs(a['loan_amount'])}, EMI {rs(a['emi'])}, APR {a['apr']}%. "
                          "Read them, tick the confirmation, and sign with the code we send to your registered mobile.",
                      f"आपका स्वीकृति पत्र और KFS तैयार है: {rs(a['loan_amount'])}, EMI {rs(a['emi'])}, APR {a['apr']}%। पढ़ें, पुष्टि पर टिक करें, "
                      "और पंजीकृत मोबाइल पर आए कोड से हस्ताक्षर करें।")
        elif sv["status"] == "SIGNED":
            text = _t(lg, f"You signed on {sv['signed_at'][:10]}. You can exit without charges until {sv['cooling_off_until'][:10]}.",
                      f"आपने {sv['signed_at'][:10]} को हस्ताक्षर किए। {sv['cooling_off_until'][:10]} तक बिना शुल्क रद्द कर सकते हैं।")
        else:
            text = _t(lg, f"The sanction is {sv['status'].lower()}.", f"स्वीकृति की स्थिति: {sv['status'].lower()}।")
        return Reply("SANCTION", lg, text, actions=[self._link(app, lg, "Open the sanction letter", "स्वीकृति पत्र खोलें")], facts={"status": sv["status"]})

    def _cooling_off(self, p, lg, app) -> Reply:
        if app.status == "SANCTIONED":
            sv = self.c.sanction.view(p, app.id)
            if sv.get("can_exit"):
                return Reply("COOLING_OFF", lg, _t(lg, f"You can exit without any charges until {sv['cooling_off_until'][:10]}: open your application and choose “Exit the loan”.",
                                                   f"{sv['cooling_off_until'][:10]} तक बिना शुल्क लोन रद्द कर सकते हैं: आवेदन खोलें और “Exit the loan” चुनें।"),
                             actions=[self._link(app, lg, "Open my application", "मेरा आवेदन खोलें")])
            return Reply("COOLING_OFF", lg, _t(lg, "The cooling-off period has ended. A person from our team can explain your options.",
                                               "कूलिंग-ऑफ अवधि समाप्त हो गई है। हमारी टीम आपको विकल्प बता सकती है।"))
        if app.status in ("DRAFT", "SUBMITTED", "IN_PROCESSING", "APPROVED"):
            return Reply("COOLING_OFF", lg, _t(lg, "You can withdraw the application at any time before sanction, free of charge: use “Withdraw” on the application page.",
                                               "स्वीकृति से पहले आप कभी भी मुफ्त में आवेदन वापस ले सकते हैं: आवेदन पेज पर “Withdraw” दबाएँ।"),
                         actions=[self._link(app, lg, "Open my application", "मेरा आवेदन खोलें")])
        return Reply("COOLING_OFF", lg, STATUS_TEXT.get(app.status, ("", ""))[lg == "hi"])

    def _rate(self, p, lg, app) -> Reply:
        try:
            sv = self.c.sanction.view(p, app.id)
            a = sv["document"]["kfs"]["part_a"]
            fees = "; ".join(f"{f['item']} {rs(f['amount'])}" for f in a["fees_to_lender"])
            return Reply("RATE", lg, _t(lg, f"Your rate is {a['interest']['effective_rate']}% p.a., floating ({a['interest']['benchmark']} {a['interest']['benchmark_rate']}% "
                                            f"{'+' if Decimal(a['interest']['spread']) >= 0 else '−'} {abs(Decimal(a['interest']['spread']))}%). Fees: {fees}. APR {a['apr']}%. "
                                            "There are no foreclosure charges.",
                                        f"आपकी ब्याज दर {a['interest']['effective_rate']}% सालाना (फ्लोटिंग) है। शुल्क: {fees}। APR {a['apr']}%। फोरक्लोज़र शुल्क नहीं है।"),
                         facts={"rate": a["interest"]["effective_rate"], "apr": a["apr"]})
        except (NotFound, ApiError):
            rate = IP.PRODUCT_LIMITS[IP.Product(app.product)].indicative_rate_pa
            fee, gst = OE.fees(app.amount_paise or 0)
            return Reply("RATE", lg, _t(lg, f"The indicative rate for this product starts at {rate}% p.a.; your final rate depends on the assessment and is shown in the offer. "
                                            f"Processing fee for your amount: {rs(fee)} + GST {rs(gst)}.",
                                        f"इस उत्पाद की अनुमानित दर {rate}% सालाना से शुरू है; अंतिम दर आकलन के बाद प्रस्ताव में दिखेगी। प्रोसेसिंग शुल्क: {rs(fee)} + GST {rs(gst)}।"),
                         facts={"indicative_rate": str(rate)})

    def _grievance(self, p, lg, app) -> Reply:
        from app.sanction.documents import LENDER
        return Reply("GRIEVANCE", lg, _t(lg, f"I am sorry. You can write to the {LENDER['grievance_officer']}. If it is not resolved within 30 days, contact the "
                                             f"{LENDER['nodal_officer']}, and then the RBI Ombudsman (cms.rbi.org.in). I can also ask a person from our team to call you.",
                                         f"क्षमा करें। आप {LENDER['grievance_officer']} को लिख सकते हैं। 30 दिन में समाधान न हो तो {LENDER['nodal_officer']} और फिर RBI लोकपाल "
                                         "(cms.rbi.org.in) से संपर्क करें। मैं हमारी टीम से आपको कॉल भी करवा सकता हूँ।"),
                     suggestions=[_t(lg, "Talk to a person", "किसी व्यक्ति से बात करें")])

    def _human(self, p, lg, app, question: str) -> Reply:
        with self.db.session() as s:
            item = s.get(WorkItem, app.id)
            if app.status in OPEN:
                s.add(WorkTask(application_id=app.id, kind="TASK", title="Borrower asked Saathi for a call-back", detail=question[:2000], status="OPEN",
                               assignee=item.assignee if item else None, due_at=utcnow() + timedelta(days=1), created_by="saathi"))
            else:
                s.add(CaseNote(application_id=app.id, author="saathi", text=f"Borrower asked for a call-back: {question[:2000]}"))
            from app.events.outbox import emit
            emit(s, "saathi.handoff", app.id, {"application_id": str(app.id)})
        return Reply("HUMAN", lg, _t(lg, "I have asked a person from our team to contact you within one working day. Your question is attached to your case.",
                                     "मैंने हमारी टीम के एक व्यक्ति से एक कार्यदिवस में आपसे संपर्क करने को कहा है। आपका सवाल आपके मामले से जोड़ दिया गया है।"),
                     facts={"handoff": True})

    def _privacy(self, p, lg, app) -> Reply:
        return Reply("PRIVACY", lg, _t(lg, "We use your data only for this loan, with the consents you gave (credit check, KYC, bank statements). Only the last "
                                           "4 digits of your Aadhaar are stored. You can withdraw a consent on your application page; some records must be kept "
                                           "by law (KYC rules) even after that.",
                                       "हम आपका डेटा केवल इस लोन के लिए और आपकी दी गई सहमति से उपयोग करते हैं। आधार के केवल अंतिम 4 अंक रखे जाते हैं। आप आवेदन पेज पर सहमति "
                                       "वापस ले सकते हैं; कानून के अनुसार कुछ रिकॉर्ड रखने पड़ते हैं।"),
                     actions=[self._link(app, lg, "Manage consents", "सहमति प्रबंधित करें")])

    # ------------------------------------------------------------------ staff
    def _brief(self, p, app: Application, intent: str) -> Reply:
        w = self.c.workbench.case(p, app.id)
        parts = [f"{app.case_no}: {app.primary_name or 'applicant'}, {rs(app.amount_paise or 0)} {app.product.replace('_', ' ').lower()}, {app.status.replace('_', ' ').lower()}."]
        it = w.get("item")
        if it:
            parts.append(f"Stage {it['stage'].replace('_', ' ').lower()}, owner {it['assignee'] or 'unassigned'}, SLA {'overdue' if it['overdue'] else f'{it['hours_left']} h left'}.")
            parts.append(f"Rules {(it['rules_result'] or '—').replace('_', ' ').lower()}, grade {it['risk_grade'] or '—'}, fraud {(it['fraud_band'] or '—').lower()}.")
        parts.append(f"Readiness {w['done']}/{w['total']}.")
        try:
            mon = self.c.monitoring.loan(p, app.id)
            if mon.get("monitored") and mon["ews"] != "GREEN":
                parts.append(f"Early warning {mon['ews'].lower()}: " + "; ".join(s["title"] for s in mon["signals"]) + ".")
        except ApiError:
            pass
        actions = w.get("next_actions") or []
        text = " ".join(parts) + (" Next: " + "; ".join(actions[:3]) + "." if actions else "")
        if intent == "NEXT_ACTIONS":
            text = ("Next actions: " + "; ".join(actions) + ".") if actions else "No pending actions on this case."
        return Reply(intent, "en", text, cards=[{"title": "Next actions", "rows": [{"label": a, "value": ""} for a in actions[:8]]}],
                     actions=[{"label": "Open the case", "href": f"/applications/{app.id}"}], facts={"done": w["done"], "total": w["total"]})

    # ------------------------------------------------------------------ fallback
    def _facts_for_llm(self, p, app: Application) -> dict[str, Any]:
        """Borrower-safe fact sheet: the same views the borrower API serves; no identifiers."""
        facts: dict[str, Any] = {"case_no": app.case_no, "status": app.status, "product": app.product,
                                 "amount_requested": rs(app.amount_paise or 0), "tenure_months": app.tenure_months}
        for key, fn in (("next_steps", lambda: self._next(p, "en", app).text), ("decision", lambda: self.c.decision.view(p, app.id).get("decision")),
                        ("offer_status", lambda: self.c.offers.view(p, app.id)["status"])):
            try:
                facts[key] = fn()
            except (NotFound, ApiError):
                pass
        return facts

    def _unknown(self, p, lg, app, text) -> Reply:
        if self.llm_enabled and not p.is_staff:
            facts = self._facts_for_llm(p, app)
            answer = self._llm(text, facts, lg)
            if answer:
                return Reply("UNKNOWN", lg, answer, source="LLM", facts={"llm_facts": list(facts)},
                             suggestions=[_t(lg, "Talk to a person", "किसी व्यक्ति से बात करें")])
        return Reply("UNKNOWN", lg, _t(lg, "Sorry, I did not understand that. ", "क्षमा करें, मैं समझ नहीं पाया। ") + HELP[lg == "hi"], source="FALLBACK",
                     suggestions=SUGGEST[lg][:3] + [_t(lg, "Talk to a person", "किसी व्यक्ति से बात करें")])

    def _llm(self, question: str, facts: dict[str, Any], lg: str) -> str | None:
        """Optional Claude fallback (docs/17 §2): one Messages call answering only from the borrower-safe facts."""
        try:
            import anthropic
        except ImportError:
            log.info("saathi LLM fallback enabled but the anthropic SDK is not installed")
            return None
        try:
            client = anthropic.Anthropic()
            resp = client.beta.messages.create(
                model=LLM_MODEL, max_tokens=1024, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                output_config={"effort": "low"},
                system=LLM_SYSTEM.format(lang="Hindi (Devanagari)" if lg == "hi" else "English"),
                messages=[{"role": "user", "content": f"<facts>{json.dumps(facts, default=str, ensure_ascii=False)}</facts>\n<question>{question}</question>"}],
            )
        except anthropic.APIError as e:
            log.warning("saathi LLM fallback failed: %s", type(e).__name__)
            return None
        if resp.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        return text or None

    # ------------------------------------------------------------------ notifications
    NOTIFY = {
        "application.submitted": ("Application received", "आवेदन प्राप्त हुआ", "We received {case}. We will tell you here as it moves.", "हमें {case} मिल गया है। हर प्रगति की सूचना यहीं मिलेगी।", ""),
        "workbench.query_raised": ("A question from our team", "हमारी टीम का एक सवाल", "Please reply on your application page so we can continue with {case}.",
                                   "कृपया आवेदन पेज पर जवाब दें ताकि {case} आगे बढ़ सके।", ""),
        "decision.approved": ("Your loan is approved", "आपका लोन मंजूर हुआ", "Good news! {case} is approved. Choose your terms in the offer.",
                              "बधाई! {case} मंजूर हो गया है। प्रस्ताव में शर्तें चुनें।", ""),
        "decision.declined": ("Decision on your application", "आपके आवेदन पर फैसला", "We could not approve {case}. The reasons are on your application page.",
                              "हम {case} मंजूर नहीं कर सके। कारण आवेदन पेज पर हैं।", ""),
        "offer.expired": ("Your offer has expired", "आपका प्रस्ताव समाप्त हुआ", "The offer on {case} was not accepted in time.", "{case} का प्रस्ताव समय पर स्वीकार नहीं हुआ।", ""),
        "sanction.issued": ("Sanction letter ready to sign", "स्वीकृति पत्र हस्ताक्षर के लिए तैयार", "Read the Key Facts Statement for {case} and sign with a code.",
                            "{case} का KFS पढ़ें और कोड से हस्ताक्षर करें।", ""),
        "sanction.signed": ("Loan sanctioned", "लोन स्वीकृत", "You signed the sanction for {case}. You may exit free of charge for 3 days.",
                            "आपने {case} की स्वीकृति पर हस्ताक्षर किए। 3 दिन तक मुफ्त में रद्द कर सकते हैं।", ""),
        "sanction.exited": ("Loan cancelled", "लोन रद्द", "You exited {case} in the cooling-off period. No charges apply.", "आपने कूलिंग-ऑफ में {case} रद्द किया। कोई शुल्क नहीं।", ""),
    }

    def on_event(self, event: dict[str, Any]) -> None:
        if event.get("topic") in self.NOTIFY:
            with self._lock:
                self._queue.append(event)

    def flush(self) -> int:
        with self._lock:
            q, self._queue = self._queue, []
        n = 0
        for ev in q:
            n += self.notify(ev)
        return n

    def notify(self, ev: dict[str, Any]) -> bool:
        spec = self.NOTIFY.get(ev.get("topic"))
        if spec is None:
            return False
        try:
            aid = uuid.UUID(str((ev.get("payload") or {}).get("application_id") or ev.get("aggregate_id")))
        except ValueError:
            return False
        title_en, title_hi, body_en, body_hi, _ = spec
        try:
            with self.db.session() as s:
                app = s.get(Application, aid)
                if app is None:
                    return False
                s.add(Notification(event_id=str(ev["id"]), user_id=app.owner_id, application_id=aid, kind=ev["topic"],
                                   title=f"{title_en} · {title_hi}", body=f"{body_en.format(case=app.case_no)} {body_hi.format(case=app.case_no)}",
                                   link=f"/applications/{aid}"))
            return True
        except IntegrityError:
            return False  # already delivered for this event

    def notifications(self, p: Principal, limit: int = 30) -> dict[str, Any]:
        with self.db.session() as s:
            rows = s.scalars(select(Notification).where(Notification.user_id == p.user_id).order_by(Notification.created_at.desc()).limit(limit)).all()
            unread = s.scalar(select(func.count()).select_from(Notification).where(Notification.user_id == p.user_id, Notification.read_at.is_(None)))
            return {"unread": unread, "items": [{"id": str(n.id), "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
                                                 "created_at": n.created_at.isoformat(), "read": n.read_at is not None} for n in rows]}

    def mark_read(self, p: Principal, ids: list[uuid.UUID] | None) -> dict[str, Any]:
        with self.db.session() as s:
            q = update(Notification).where(Notification.user_id == p.user_id, Notification.read_at.is_(None))
            if ids:
                q = q.where(Notification.id.in_(ids))
            s.execute(q.values(read_at=utcnow()))
        return self.notifications(p)

    def history(self, p: Principal, app_id: uuid.UUID | None, limit: int = 40) -> list[dict[str, Any]]:
        with self.db.session() as s:
            q = select(SaathiMessage).where(SaathiMessage.user_id == p.user_id)
            if app_id:
                q = q.where(SaathiMessage.application_id == app_id)
            rows = list(s.scalars(q.order_by(SaathiMessage.created_at.desc()).limit(limit)))[::-1]
            return [{"question": m.question, "answer": m.answer, "intent": m.intent, "lang": m.lang, "at": m.created_at.isoformat()} for m in rows]

    def purge(self) -> int:
        with self.db.session() as s:
            return s.query(SaathiMessage).filter(SaathiMessage.created_at < utcnow() - timedelta(days=RETENTION_DAYS)).delete()

