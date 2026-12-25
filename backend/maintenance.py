"""A local, nonblocking reader/writer lock shared by the API and cleanup CLI."""

from contextlib import contextmanager
import os
from pathlib import Path

import portalocker

# All containerized API and maintenance processes mount the same lock volume.
LOCK_FILE = Path(os.getenv("REVIEW_LOCK_FILE", Path(__file__).resolve().parents[1] / ".review.lock"))


class MaintenanceBusy(RuntimeError):
    pass


@contextmanager
def guard(*, exclusive=False):
    """Refuse conflicting local operations immediately. Every participant must share this lock file."""
    mode = portalocker.LOCK_EX if exclusive else portalocker.LOCK_SH
    lock = portalocker.Lock(LOCK_FILE, mode="a+b", timeout=0, flags=mode | portalocker.LOCK_NB)
    try:
        lock.acquire()
    except (portalocker.exceptions.LockException, OSError) as exc:
        raise MaintenanceBusy("Cannot establish exclusive maintenance or shared API access") from exc
    try:
        yield
    finally:
        lock.release()
