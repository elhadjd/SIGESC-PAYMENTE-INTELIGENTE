"""Periodic lease renewal on an independent MySQL session (Sprint A2.5.2).

Never shares a SQLAlchemy Session across threads. The processing thread polls
``lost`` / ``cancelled`` at safe checkpoints before final persistence.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import get_logger
from app.services.job_claim import JobOwnership, renew_job_lease

logger = get_logger(__name__)


class LeaseHeartbeat:
    """Background renewer for a single job ownership."""

    def __init__(
        self,
        ownership: JobOwnership,
        *,
        interval_seconds: float,
        session_factory: sessionmaker[Session],
        cancelled: threading.Event | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("heartbeat interval must be positive")
        self.ownership = ownership
        self.interval_seconds = interval_seconds
        self._session_factory = session_factory
        self._cancelled = cancelled or threading.Event()
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name=f"lease-hb-{self.ownership.job_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def lost(self) -> bool:
        return self._lost.is_set()

    def should_abort(self) -> bool:
        return self._lost.is_set() or self._cancelled.is_set()

    def check_or_raise(self, exc_factory: Callable[[], BaseException]) -> None:
        if self.should_abort():
            raise exc_factory()

    def _run(self) -> None:
        # First wait one interval — claim already set a fresh locked_at.
        while not self._stop.wait(self.interval_seconds):
            if self._cancelled.is_set():
                self._lost.set()
                return
            db = self._session_factory()
            try:
                ok = renew_job_lease(
                    db,
                    self.ownership.job_id,
                    self.ownership.worker_id,
                    lease_token=self.ownership.lease_token,
                )
                if not ok:
                    logger.warning(
                        "lease_heartbeat_lost job_id=%s worker=%s",
                        self.ownership.job_id,
                        self.ownership.worker_id,
                    )
                    self._lost.set()
                    return
            except Exception:
                logger.exception(
                    "lease_heartbeat_error job_id=%s",
                    self.ownership.job_id,
                )
                self._lost.set()
                return
            finally:
                db.close()
