"""Builds every long-lived service once per process (API or worker)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.connectors import models as _conn_models  # noqa: F401  (registers tables)
from app.connectors.service import ConnectorService
from app.core.config import Settings
from app.eligibility.service import TRIGGERS, EligibilityService
from app.core.crypto import BlindIndexer, Cipher
from app.core.db import Database
from app.core.schema import ensure_schema
from app.core.idempotency import IdempotencyStore
from app.documents import models as _doc_models  # noqa: F401  (registers tables)
from app.documents.jobs import JobQueue, Worker
from app.documents.ocr import RapidOcrEngine
from app.documents.pipeline import Pipeline, PipelineDeps
from app.documents.service import DocumentService
from app.documents.storage import BlobStore
from app.events.outbox import Relay
from app.property import models as _prop_models  # noqa: F401  (registers tables)
from app.property.service import PropertyService
from app.risk import models as _risk_models  # noqa: F401  (registers tables)
from app.risk.service import RiskService
from app.fraud import models as _fraud_models  # noqa: F401  (registers tables)
from app.fraud.service import TRIGGERS as FRAUD_TRIGGERS
from app.fraud.service import FraudService
from app.rules import models as _rules_models  # noqa: F401  (registers tables)
from app.rules.service import TRIGGERS as RULE_TRIGGERS
from app.rules.service import RulesService
from app.decision import models as _decision_models  # noqa: F401  (registers tables)
from app.decision.service import DecisionService
from app.workbench import models as _wb_models  # noqa: F401  (registers tables)
from app.workbench.service import TRIGGERS as WB_TRIGGERS
from app.workbench.service import WorkbenchService
from app.passport import models as _passport_models  # noqa: F401  (registers tables)
from app.passport.service import PassportService
from app.passport.signing import Signer
from app.offers import models as _offer_models  # noqa: F401  (registers tables)
from app.offers.service import OfferService
from app.sanction import models as _sanction_models  # noqa: F401  (registers tables)
from app.sanction.service import SanctionService
from app.reports.service import ReportService
from app.monitoring import models as _mon_models  # noqa: F401  (registers tables)
from app.monitoring.service import MonitoringService
from app.dashboard import models as _dash_models  # noqa: F401  (registers tables)
from app.dashboard.service import TOPICS as DASH_TOPICS
from app.dashboard.service import DashboardService
from app.saathi import models as _saathi_models  # noqa: F401  (registers tables)
from app.saathi.service import SaathiService
from app.voice.service import VoiceService
from app.intake.service import IntakeService
from app.kyc import models as _kyc_models  # noqa: F401  (registers tables)
from app.kyc.face import FaceEngine
from app.kyc.otp import OtpService, RateLimiter, SmsGateway
from app.kyc.providers import Providers
from app.kyc.service import KycService
from app.vault.aadhaar_vault import AadhaarVault


@dataclass
class Container:
    settings: Settings
    db: Database
    vault_db: Database
    vault: AadhaarVault
    cipher: Cipher
    indexer: BlindIndexer
    blobs: BlobStore
    intake: IntakeService
    documents: DocumentService
    idempotency: IdempotencyStore
    relay: Relay
    pipeline: Pipeline
    queue: JobQueue
    worker: Worker
    kyc: KycService
    sms: SmsGateway
    connectors: ConnectorService
    eligibility: EligibilityService
    property: PropertyService
    risk: RiskService
    fraud: FraudService
    rules: RulesService
    decision: DecisionService
    workbench: WorkbenchService
    passport: PassportService
    offers: OfferService
    sanction: SanctionService
    reports: ReportService
    monitoring: MonitoringService
    dashboard: DashboardService
    saathi: SaathiService | None = None
    voice: VoiceService | None = None

    def dispose(self) -> None:
        self.db.dispose()
        self.vault_db.dispose()


def build(settings: Settings, *, ocr=None, providers=None, faces=None) -> Container:
    for url in (settings.database_url, settings.vault_database_url):
        if url.startswith("sqlite:///") and ":memory:" not in url:
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    db = Database(settings.database_url)
    vault_db = Database(settings.vault_database_url)
    cipher = Cipher(settings.data_key_bytes)
    indexer = BlindIndexer(settings.hmac_key_bytes)
    vault = AadhaarVault(vault_db, settings.vault_key_bytes, settings.hmac_key_bytes)
    blobs = BlobStore(settings.blob_dir, settings.blob_key_bytes)
    ensure_schema(db, settings.database_url, settings.env)  # Alembic in dev/prod, create_all in tests
    vault.create_schema()

    intake = IntakeService(db, vault, cipher, indexer, settings)
    intake.ensure_reference_rows()
    engine = ocr or RapidOcrEngine(threads=settings.ocr_threads, max_side=settings.ocr_max_side_px)
    pipeline = Pipeline(PipelineDeps(db, blobs, cipher, indexer, vault, engine, settings))
    queue = JobQueue(db, settings.job_lease_seconds, settings.job_max_attempts)
    relay = Relay(db)
    # retention: documents of applications that never became loans are kept for a limited time
    for topic in ("application.withdrawn", "application.expired"):
        relay.subscribe(topic, lambda ev: pipeline.set_retention(ev["aggregate_id"], settings.non_loan_retention_days))
    limiter = RateLimiter(db)
    sms = SmsGateway(keep_codes=settings.env != "prod")
    otp = OtpService(db, indexer, sms, limiter)
    prov = providers or Providers.simulated()
    kyc = KycService(db, cipher, indexer, vault, blobs, otp, limiter, prov, faces or FaceEngine(), settings, intake)
    connectors = ConnectorService(db, cipher, indexer, blobs, otp, settings, queue, prov.registry)
    relay.subscribe("document.processed", connectors.ingest_document)
    eligibility = EligibilityService(db, cipher)
    for topic in TRIGGERS:
        relay.subscribe(topic, eligibility.on_event)
    relay.after_batch(eligibility.flush)  # many events → one recompute per application
    risk = RiskService(db, eligibility)
    for topic in TRIGGERS:
        relay.subscribe(topic, risk.on_event)
    relay.after_batch(risk.flush)  # runs after the eligibility flush: reads its fresh snapshot
    fraud = FraudService(db, cipher, indexer)
    for topic in FRAUD_TRIGGERS:
        relay.subscribe(topic, fraud.on_event)
    relay.after_batch(fraud.flush)  # after eligibility: reads its INCOME_SHORTFALL flag
    rules = RulesService(db, eligibility, risk, fraud)
    rules.ensure_default()
    for topic in RULE_TRIGGERS:
        relay.subscribe(topic, rules.on_event)
    relay.after_batch(rules.flush)  # last: reads the fresh eligibility, risk and fraud snapshots
    decision = DecisionService(db, rules, intake, stp_enabled=settings.stp_enabled)
    relay.subscribe("rules.evaluated", decision.on_event)  # straight-through approval of clean cases
    relay.after_batch(decision.flush)
    workbench = WorkbenchService(db, sla_days=settings.sla_working_days, auto_assign=settings.auto_assign)
    workbench.ensure_roster()
    workbench.backfill()
    for topic in WB_TRIGGERS:
        relay.subscribe(topic, workbench.on_event)
    relay.after_batch(workbench.flush)  # last: reads the rules and decision state just written
    passport = PassportService(db, Signer(settings.data_key_bytes + settings.hmac_key_bytes))
    for topic in ("decision.approved", "decision.declined"):
        relay.subscribe(topic, passport.on_event)
    relay.after_batch(passport.flush)  # one signed passport per decision
    offers = OfferService(db, intake)
    relay.subscribe("decision.approved", offers.on_event)
    relay.after_batch(offers.flush)  # offer options for every approval
    sanction = SanctionService(db, cipher, otp, sms, intake, settings.env)
    relay.subscribe("offer.accepted", sanction.on_event)
    relay.after_batch(sanction.flush)  # sanction letter + KFS once an offer is accepted
    monitoring = MonitoringService(db, risk, settings.env)
    for topic in ("data.bureau_pulled", "data.aa_fetched", "fraud.assessed", "fraud.confirmed", "property.valued"):
        relay.subscribe(topic, monitoring.on_event)  # re-check a monitored loan when its data changes
    relay.after_batch(monitoring.flush)
    dashboard = DashboardService(db)
    for topic in DASH_TOPICS:
        relay.subscribe(topic, dashboard.on_event)
    relay.after_batch(dashboard.flush)  # exactly-once daily rollups
    dashboard.backfill()  # first start: replay the stored outbox once
    worker = Worker(queue, pipeline, blobs)
    worker.handlers["aa_fetch"] = connectors.aa_fetch
    c = Container(
        settings=settings, db=db, vault_db=vault_db, vault=vault, cipher=cipher, indexer=indexer, blobs=blobs,
        intake=intake, documents=DocumentService(db, blobs, cipher, indexer, settings, intake),
        idempotency=IdempotencyStore(db), relay=relay, pipeline=pipeline, queue=queue,
        worker=worker, kyc=kyc, sms=sms, connectors=connectors, eligibility=eligibility,
        property=PropertyService(db, seed_per_locality=settings.market_seed_per_locality), risk=risk, fraud=fraud, rules=rules, decision=decision, workbench=workbench, passport=passport, offers=offers, sanction=sanction, reports=ReportService(db), monitoring=monitoring, dashboard=dashboard,
    )
    # Saathi answers through every feature's borrower-facing view, so it needs the finished container
    c.saathi = SaathiService(db, c, llm_enabled=settings.saathi_llm_enabled)
    for topic in SaathiService.NOTIFY:
        relay.subscribe(topic, c.saathi.on_event)
    relay.after_batch(c.saathi.flush)  # borrower notifications, exactly once per event
    c.voice = VoiceService(intake, engine, settings, limiter)  # docs/18: completeness + in-memory prefill
    return c
