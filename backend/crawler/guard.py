"""Start guards shared by the crawler and its supervisor: the OS lock and the stop marker.

The stop marker `ELO_DATA_DIR/crawler-stopped.txt` is written when the crawler stops by a refusal
(exit 1) or the supervisor gives up after repeated crashes. While it exists no start is allowed
(supervisor or crawler). Only the owner deletes it, after reading the log; no code ever does.
"""

import logging
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Final

from backend.crawler.errors import CrawlerError

logger = logging.getLogger(__name__)

STOP_MARKER_NAME: Final[str] = "crawler-stopped.txt"
_MAX_REASON_CHARS: Final[int] = 200


class SingleInstanceLock:
    """A non-blocking OS file lock; the OS frees it when the process ends."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._file: IO[bytes] | None = None

    def acquire(self) -> bool:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self._path, "a+b")  # noqa: SIM115 - kept open for the lock's lifetime
        try:
            handle.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._file = handle
        return True

    def release(self) -> None:
        handle, self._file = self._file, None
        if handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()


def find_refusal(exc: BaseException) -> CrawlerError | None:
    """The first CrawlerError in the exception's __cause__/__context__ chain (cycle-safe)."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, CrawlerError):
            return current
        for link in (current.__cause__, current.__context__):
            if link is not None:
                pending.append(link)
    return None


def marker_path(data_dir: Path) -> Path:
    return Path(data_dir) / STOP_MARKER_NAME


def write_stop_marker(
    data_dir: Path,
    reason: str,
    now: datetime | None = None,
    alert: Callable[[str], None] | None = None,
) -> None:
    """Write the marker (reason and UTC time); never raises.

    An existing marker is kept silently. Any other OSError is logged at ERROR and alerted, because
    without the marker nothing blocks a restart: the owner must disable the crawler task."""
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    try:
        path = marker_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(f"{reason}\nstopped at {stamp}\n")
    except FileExistsError:
        pass
    except OSError as exc:
        message = (
            f"stop marker could not be written: disable the ELO crawler task ({type(exc).__name__})"
        )
        logger.error(message)
        if alert is not None:
            try:
                alert(message)
            except Exception as alert_exc:
                logger.warning("Alert failed (%s)", type(alert_exc).__name__)


def stop_marker_reason(data_dir: Path) -> str | None:
    """The reason (first line) when the marker exists, else None."""
    path = marker_path(data_dir)
    if not path.exists():
        return None
    try:
        first = path.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
    except OSError:
        first = []
    return (first[0] if first else "no reason recorded")[:_MAX_REASON_CHARS]


def start_refused_message(reason: str) -> str:
    return (
        f"crawler start refused: {STOP_MARKER_NAME} exists ({reason}); "
        "delete it after checking the log"
    )
