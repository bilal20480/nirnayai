"""Document worker process: ``python -m app.worker``.

Runs OCR and verification outside the API so uploads return instantly and the API stays
responsive while the CPU is busy. One worker per machine with 4 ONNX threads was the best
setting measured on the dev laptop (docs/02 §4.6). Several workers can run safely: jobs are
claimed with leases.
"""

from __future__ import annotations

import logging
import signal
import threading

from app.container import build
from app.core.config import get_settings
from app.core.logging import configure_logging

log = logging.getLogger("nirnay.worker")


def main() -> None:
    configure_logging()
    settings = get_settings()
    c = build(settings)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    log.info("document worker started (ocr threads=%s, max side=%spx)", settings.ocr_threads, settings.ocr_max_side_px)
    try:
        c.worker.run_forever(stop, settings.worker_poll_seconds)
    finally:
        c.dispose()
        log.info("document worker stopped")


if __name__ == "__main__":
    main()
