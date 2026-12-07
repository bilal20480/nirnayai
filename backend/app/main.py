"""NIRNAY AI backend — application factory.

Run locally:
    python scripts/init_env.py                      # once: creates .env with fresh keys
    uvicorn app.asgi:app --port 8010                # API (docs at /docs)
    python -m app.worker                            # document OCR worker (separate process)
"""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.container import Container, build
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.documents.router import router as documents_router
from app.intake.router import router as intake_router
from app.kyc.router import router as kyc_router
from app.connectors.router import router as connectors_router
from app.eligibility.router import router as eligibility_router
from app.property.router import router as property_router
from app.risk.router import router as risk_router
from app.fraud.router import router as fraud_router
from app.rules.router import router as rules_router
from app.decision.router import router as decision_router
from app.workbench.router import router as workbench_router
from app.passport.router import router as passport_router
from app.offers.router import router as offers_router
from app.monitoring.router import router as monitoring_router
from app.dashboard.router import router as dashboard_router
from app.saathi.router import router as saathi_router
from app.sanction.router import router as sanction_router
from app.voice.router import router as voice_router

log = logging.getLogger("nirnay")


class BackgroundJobs:
    """One daemon thread in the API process: outbox relay every second; draft expiry,
    idempotency-key cleanup and document retention purge hourly. (OCR runs in the worker.)"""

    def __init__(self, c: Container) -> None:
        self._c, self._s = c, c.settings
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="nirnay-jobs", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        elapsed_sweep = self._s.expiry_sweep_seconds  # run the sweep once at startup
        elapsed_monitor = self._s.monitoring_interval_seconds  # and a monitoring cycle
        while not self._stop.is_set():
            try:
                self._c.relay.run_once()
                if elapsed_monitor >= self._s.monitoring_interval_seconds:
                    lapsed = self._c.offers.sweep_expired()  # Feature 13: offers not accepted in time
                    r = self._c.monitoring.run_cycle()
                    log.info("monitoring: %s (lapsed offers %s)", r["counts"], lapsed)
                    elapsed_monitor = 0.0
                if elapsed_sweep >= self._s.expiry_sweep_seconds:
                    expired = self._c.intake.expire_stale_drafts()
                    purged = self._c.idempotency.purge_expired(self._s.idempotency_ttl_hours)
                    docs = self._c.pipeline.purge_expired() + self._c.connectors.purge()
                    self._c.dashboard.purge()  # processed-event ids older than the relay's retry span
                    self._c.saathi.purge()  # conversation log older than 90 days
                    if expired or purged or docs:
                        log.info("housekeeping: expired %s drafts, purged %s keys, deleted %s documents", expired, purged, docs)
                    elapsed_sweep = 0.0
            except Exception:  # keep the worker alive; errors are logged and retried
                log.exception("background job failed")
            self._stop.wait(self._s.outbox_poll_seconds)
            elapsed_sweep += self._s.outbox_poll_seconds
            elapsed_monitor += self._s.outbox_poll_seconds


def create_app(settings: Settings | None = None, *, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    if settings.env != "test":
        configure_logging()
    c = container or build(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        jobs = BackgroundJobs(c) if settings.run_background_jobs else None
        if jobs:
            jobs.start()
        yield
        if jobs:
            jobs.stop()
        c.dispose()

    app = FastAPI(
        title="NIRNAY AI — Mortgage Underwriting Engine",
        version="0.2.0",
        description="Feature 1: application intake · Feature 2: document upload, OCR and verification.",
        lifespan=lifespan,
    )
    app.state.container = c
    app.state.settings = settings
    app.state.db = c.db
    app.state.intake = c.intake
    app.state.idempotency = c.idempotency
    app.state.relay = c.relay
    app.state.relay.subscribe("*", lambda ev: log.info("event %s %s", ev["topic"], ev["aggregate_id"]))

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "If-Match", "If-None-Match", "Idempotency-Key", "X-User-Id", "X-User-Role", "X-Pdf-Password"],
        expose_headers=["ETag", "Location", "Idempotent-Replayed"],
    )
    install_error_handlers(app)
    app.include_router(intake_router)
    app.include_router(documents_router)
    app.include_router(kyc_router)
    app.include_router(connectors_router)
    app.include_router(eligibility_router)
    app.include_router(property_router)
    app.include_router(risk_router)
    app.include_router(fraud_router)
    app.include_router(rules_router)
    app.include_router(decision_router)
    app.include_router(workbench_router)
    app.include_router(passport_router)
    app.include_router(offers_router)
    app.include_router(monitoring_router)
    app.include_router(dashboard_router)
    app.include_router(saathi_router)
    app.include_router(sanction_router)
    app.include_router(voice_router)

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
