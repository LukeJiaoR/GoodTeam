"""Route Stop to the process holding the original native Worker handle."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import time
from uuid import UUID, uuid4

from goodteam_os.memory_storage import atomic_write, read_bytes
from goodteam_os.skills.filesystem import directory, open_lock_file


@contextmanager
def _slot(job_root, *, create):
    root = Path(job_root) / ".native-control"
    if not create and not root.exists():
        yield root, None
        return
    with directory(root, create=create) as parent:
        try:
            fd = open_lock_file(parent, "owner.lock", create=create)
        except FileNotFoundError:
            yield root, None
            return
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield root, False
            else:
                yield root, True
        finally:
            os.close(fd)


def _owner_nonce(root):
    raw = read_bytes(root / "owner", maximum=32)
    if raw is None:
        return None
    try:
        nonce = raw.decode("ascii")
        return nonce if UUID(nonce).hex == nonce else None
    except (UnicodeError, ValueError):
        return None


def live_owner(job_root):
    with _slot(job_root, create=False) as (root, acquired):
        return _owner_nonce(root) if acquired is False else None


@contextmanager
def owned_control(job_root):
    with _slot(job_root, create=True) as (root, acquired):
        if acquired is not True:
            raise ValueError("This native Worker already has a control owner.")
        nonce = uuid4().hex
        # The nonce changes even when recovery targets the same job directory.
        atomic_write(root / "owner", nonce.encode("ascii"))
        try:
            yield root, nonce
        finally:
            (root / "owner").unlink(missing_ok=True)


def cancellation_requested(control):
    root, nonce = control
    return read_bytes(root / ("abort-" + nonce), maximum=32) == nonce.encode("ascii")


def acknowledge_stop(control):
    root, nonce = control
    atomic_write(root / ("stopped-" + nonce), nonce.encode("ascii"))


def request_stop(job_root, *, wait_for_ack):
    nonce = live_owner(job_root)
    if not nonce:
        return {"accepted": False, "control_state": "not_running", "action": "abort"}
    root = Path(job_root) / ".native-control"
    value = nonce.encode("ascii")
    atomic_write(root / ("abort-" + nonce), value)
    deadline = time.monotonic() + (5 if wait_for_ack else 0)
    while True:
        if read_bytes(root / ("stopped-" + nonce), maximum=32) == value:
            return {"accepted": True, "control_state": "stopped", "action": "abort"}
        if time.monotonic() >= deadline or live_owner(job_root) != nonce:
            return {"accepted": True, "control_state": "requested", "action": "abort"}
        time.sleep(0.1)
