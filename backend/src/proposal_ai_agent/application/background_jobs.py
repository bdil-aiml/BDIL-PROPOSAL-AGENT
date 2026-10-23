"""Bounded in-process execution; checkpoints remain owned by the existing engine."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import logging
import os
import threading
from typing import Callable

from .persistence.db import close_thread_connection

logger = logging.getLogger(__name__)


class JobCapacityError(RuntimeError):
    pass


class BackgroundJobs:
    def __init__(self, max_workers: int = 2):
        if not 1 <= max_workers <= 8:
            raise ValueError("PROPOSAL_APP_MAX_ACTIVE_JOBS must be between 1 and 8")
        self._slots = threading.BoundedSemaphore(max_workers)
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="proposal-job")

    def submit(self, operation: Callable, *args) -> Future:
        if not self._slots.acquire(blocking=False):
            raise JobCapacityError("Generation capacity is full; retry later")
        try:
            return self._executor.submit(self._run, operation, args)
        except BaseException:
            self._slots.release()
            raise

    def _run(self, operation, args):
        try:
            return operation(*args)
        except Exception:
            logger.exception("background proposal execution failed")
            raise
        finally:
            try:
                close_thread_connection()
            finally:
                self._slots.release()

    def shutdown(self):
        self._executor.shutdown(wait=True, cancel_futures=False)


_lock = threading.Lock()
_workers: BackgroundJobs | None = None


def submit_job(operation: Callable, *args) -> Future:
    global _workers
    with _lock:
        if _workers is None:
            _workers = BackgroundJobs(int(os.environ.get("PROPOSAL_APP_MAX_ACTIVE_JOBS", "2")))
        return _workers.submit(operation, *args)


def shutdown_jobs():
    global _workers
    # Application lifespan stops accepting requests before draining this pool.
    with _lock:
        if _workers is not None:
            _workers.shutdown()
            _workers = None
