"""Tests for the repository-scoped generation lock (M7).

These tests exercise the lock across real OS processes where necessary,
because the lock is an OS advisory lock that must be observable between
processes.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.knowledge import generate
from app.knowledge.errors import KiteHutError
from app.knowledge.lock import (
    DEFAULT_LOCK_TIMEOUT_SECONDS,
    GenerationLock,
    GenerationLockTimeoutError,
    lock_path_for,
)
from app.knowledge.safe_io import OutputLayout

SAMPLE = {
    "pkg/__init__.py": "",
    "pkg/util.py": "def helper(x):\n    return x + 1\n",
    "pkg/core.py": "from pkg.util import helper\n\ndef main():\n    return helper(1)\n",
}


def _write_tree(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _ensure_kitehut(root: Path) -> None:
    """Run one generation so .kitehut (and the lock file parent) exists."""
    result = generate(root)
    assert result.ok, result.errors


# ---------------------------------------------------------------------------
# In-process basics
# ---------------------------------------------------------------------------


def test_lock_acquires_when_free(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    layout = OutputLayout(root)
    lock = GenerationLock(layout.base, timeout_seconds=1.0)
    with lock:
        assert lock._locked is True
        # A second handle in the same process reports already-locked for us;
        # the OS lock is held, so a fresh lock object must block.
        other = GenerationLock(layout.base, timeout_seconds=0.1)
        with pytest.raises(GenerationLockTimeoutError):
            other.acquire()
    # After release, a fresh lock acquires cleanly.
    again = GenerationLock(layout.base, timeout_seconds=1.0)
    with again:
        assert again._locked is True


def test_lock_release_allows_reacquire(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    layout = OutputLayout(root)
    first = GenerationLock(layout.base, timeout_seconds=1.0)
    first.acquire()
    first.release()
    assert first._locked is False
    second = GenerationLock(layout.base, timeout_seconds=1.0)
    with second:
        assert second._locked is True


def test_lock_timeout_raises_documented_exception(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    layout = OutputLayout(root)
    holder = GenerationLock(layout.base, timeout_seconds=5.0)
    holder.acquire()
    try:
        contender = GenerationLock(layout.base, timeout_seconds=0.1)
        with pytest.raises(GenerationLockTimeoutError):
            contender.acquire()
    finally:
        holder.release()


def test_lock_rejects_symlink(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    layout = OutputLayout(root)
    lockfile = layout.base / ".generation.lock"
    # Replace lock file with a symlink to a target outside.
    if lockfile.exists():
        lockfile.unlink()
    target = tmp_path / "target.txt"
    target.write_text("x", encoding="utf-8")
    try:
        os.symlink(target, lockfile)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks not available")
    lock = GenerationLock(layout.base, timeout_seconds=0.1)
    with pytest.raises(KiteHutError):
        lock.acquire()
    # Cleanup symlink.
    lockfile.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Cross-process helpers
# ---------------------------------------------------------------------------


def _holder_script() -> str:
    """Python source run in a subprocess to hold the generation lock."""
    return (
        "import sys, time\n"
        "sys.path.insert(0, {src!r})\n"
        "from pathlib import Path\n"
        "from app.knowledge.lock import GenerationLock\n"
        "root = Path({root!r})\n"
        "lock = GenerationLock(root / '.kitehut', timeout_seconds=30.0)\n"
        "lock.acquire()\n"
        "Path({ready!r}).write_text('ready', encoding='utf-8')\n"
        "time.sleep({hold})\n"
        "lock.release()\n"
    )


def _run_holder(root: Path, hold: float, ready: Path) -> subprocess.Popen:
    src = str(Path(__file__).resolve().parents[2])  # backend/
    script = _holder_script().format(src=src, root=str(root), ready=str(ready), hold=hold)
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    # Wait for ready marker (bounded).
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if ready.exists():
            return proc
        if proc.poll() is not None:
            _, stderr = proc.communicate()
            text = stderr.decode("utf-8", errors="replace") if stderr else ""
            raise RuntimeError(f"holder exited early: {text}")
        time.sleep(0.05)
    proc.kill()
    proc.communicate()
    raise RuntimeError("holder did not become ready")


# ---------------------------------------------------------------------------
# Cross-process tests
# ---------------------------------------------------------------------------


def test_second_process_cannot_acquire_held_lock(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    ready = tmp_path / "ready.txt"
    proc = _run_holder(root, hold=5.0, ready=ready)
    try:
        lock = GenerationLock(OutputLayout(root).base, timeout_seconds=0.2)
        with pytest.raises(GenerationLockTimeoutError):
            lock.acquire()
    finally:
        proc.communicate(timeout=10)


def test_process_termination_releases_lock(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    ready = tmp_path / "ready.txt"
    proc = _run_holder(root, hold=60.0, ready=ready)
    # Terminate (simulate crash) while holding the lock.
    proc.terminate()
    proc.wait(timeout=10)
    # Now a fresh process/lock must acquire cleanly.
    lock = GenerationLock(OutputLayout(root).base, timeout_seconds=2.0)
    with lock:
        assert lock._locked is True


def test_generation_succeeds_after_crash(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    ready = tmp_path / "ready.txt"
    # Hold the lock via a subprocess, then kill it (crash).
    proc = _run_holder(root, hold=60.0, ready=ready)
    proc.terminate()
    proc.wait(timeout=10)
    # Generation must succeed now.
    result = generate(root)
    assert result.ok, result.errors
    # Artifacts valid.
    from app.knowledge import load_graph, check_freshness
    g = load_graph(root)
    assert g.files
    assert check_freshness(root).state == "fresh"


def test_concurrent_generation_no_corruption(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    src = str(Path(__file__).resolve().parents[2])
    script = (
        "import sys\n"
        "sys.path.insert(0, {src!r})\n"
        "from pathlib import Path\n"
        "from app.knowledge import generate\n"
        "root = Path({root!r})\n"
        "r = generate(root)\n"
        "print('OK' if r.ok else 'FAIL:' + ';'.join(r.errors))\n"
    ).format(src=src, root=str(root))

    # Launch two generators at the same time.
    procs = []
    for _ in range(2):
        p = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        procs.append(p)
    results = []
    for p in procs:
        out, err = p.communicate(timeout=60)
        results.append(
            (
                p.returncode,
                out.decode("utf-8", errors="replace").strip(),
                err.decode("utf-8", errors="replace").strip(),
            )
        )
    # Both must succeed.
    for rc, out, err in results:
        assert rc == 0, (rc, err)
        assert out == "OK", out
    # Final artifacts must be valid.
    from app.knowledge import load_graph
    g = load_graph(root)
    assert g.files
    # Validate via CLI subprocess.
    import subprocess as _sp
    v = _sp.run(
        [sys.executable, "-m", "app.cli.main", "validate", str(root)],
        cwd=src,
        capture_output=True,
    )
    vout = v.stdout.decode("utf-8", errors="replace")
    verr = v.stderr.decode("utf-8", errors="replace")
    assert v.returncode == 0, vout + verr


def test_lock_file_persists_after_release(tmp_path):
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    layout = OutputLayout(root)
    lock = GenerationLock(layout.base, timeout_seconds=1.0)
    with lock:
        pass
    # Lock file is never deleted.
    assert lock_path_for(root).exists()


def test_crash_holder_releases_os_lock(tmp_path):
    """Alias clarity: a killed holder must not leave a stuck lock."""
    root = _write_tree(tmp_path / "r", SAMPLE)
    _ensure_kitehut(root)
    ready = tmp_path / "ready.txt"
    proc = _run_holder(root, hold=60.0, ready=ready)
    proc.kill()
    proc.wait(timeout=10)
    lock = GenerationLock(OutputLayout(root).base, timeout_seconds=2.0)
    with lock:
        assert lock._locked is True
