"""Cross-platform repository-scoped generation lock.

The lock is an OS advisory lock on a persistent file inside ``.kitehut``:

* POSIX (Linux/macOS): ``fcntl.flock(LOCK_EX | LOCK_NB)``.
* Windows: ``msvcrt.locking`` on the first byte of the file.

An OS lock is released automatically when the holding process exits or is
killed, so a crashed writer never leaves a permanently stuck repository.  The
lock file itself is never deleted: deleting a lock file while another process
holds it creates a race where two different inodes are both "locked".
"""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path
from typing import Optional

from app.knowledge.errors import KiteHutError
from app.knowledge.safe_io import OutputLayout

LOCK_FILE_NAME = ".generation.lock"
DEFAULT_LOCK_TIMEOUT_SECONDS = 30.0
_POLL_INTERVAL_SECONDS = 0.05


class GenerationLockTimeoutError(KiteHutError):
    """Raised when the generation lock cannot be acquired in time."""


class GenerationLock:
    """Repository-scoped exclusive lock for one generation run."""

    def __init__(self, base: Path, *, timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS):
        self.base = Path(base)
        self.lock_path = self.base / LOCK_FILE_NAME
        self.timeout_seconds = max(0.0, float(timeout_seconds))
        self._handle: Optional[object] = None
        self._locked = False

    def _open(self):
        # Binary append: never truncates the persistent lock file, and works on
        # both POSIX and Windows.  One byte is required for msvcrt.locking.
        handle = open(self.lock_path, "a+b")
        if os.name == "nt":
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
        handle.seek(0)
        return handle

    def _try_lock(self, handle) -> bool:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    return False
                raise
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                return False
            raise

    def acquire(self) -> "GenerationLock":
        if self._locked:
            return self
        if self.lock_path.is_symlink():
            raise KiteHutError(
                f"Refusing to lock through a symbolic link: {LOCK_FILE_NAME}"
            )
        try:
            handle = self._open()
        except OSError as exc:
            raise KiteHutError(
                f"Cannot open generation lock {LOCK_FILE_NAME}: {exc}"
            ) from exc

        deadline = time.monotonic() + self.timeout_seconds
        try:
            while True:
                if self._try_lock(handle):
                    self._handle = handle
                    self._locked = True
                    return self
                if time.monotonic() >= deadline:
                    raise GenerationLockTimeoutError(
                        "Another KiteHut generation is already running for this "
                        f"repository (lock file .kitehut/{LOCK_FILE_NAME}). "
                        f"Waited {self.timeout_seconds:g}s. Retry after it finishes, "
                        "or raise the lock timeout."
                    )
                time.sleep(min(_POLL_INTERVAL_SECONDS, max(0.01, deadline - time.monotonic())))
        except BaseException:
            # Never leak a half-acquired handle or lock.
            if self._locked:
                self._unlock(handle)
            try:
                handle.close()
            except OSError:
                pass
            self._handle = None
            self._locked = False
            raise

    @staticmethod
    def _unlock(handle) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            # Closing the handle also releases an OS lock on process exit.
            pass

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            if self._locked:
                self._unlock(handle)
        finally:
            self._locked = False
            try:
                handle.close()
            except OSError:
                pass

    def __enter__(self) -> "GenerationLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def lock_path_for(root: Path) -> Path:
    """Return the persistent lock path for a repository root."""
    return OutputLayout(root).base / LOCK_FILE_NAME
