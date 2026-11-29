"""Serialize one logical Worker key across legacy and Skill creation paths.

This preserves legacy create semantics while preventing a simultaneous legacy
and Skill request from both winning a previously unused key. The lock is only a
creation concurrency boundary; protected Skill registries remain authoritative.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
from functools import wraps
import hashlib
import os
from pathlib import Path
import threading
from collections.abc import Iterator

from .filesystem import directory, open_lock_file

_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}
_HELD = threading.local()
SKILL_JOB_STAGING_PREFIX = ".skill-prepare-"


def published_job_paths(jobs: Path) -> Iterator[Path]:
    """The Skill publisher renames its staging directory before a job can start."""
    return (path for path in jobs.iterdir() if not path.name.startswith(SKILL_JOB_STAGING_PREFIX))


@contextmanager
def _creation_lock(root: Path, key: str):
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    location = root.expanduser().resolve() / ".goodteam" / "workers" / "creation-locks"
    identity = str(location / digest)
    with _GUARD:
        lock = _LOCKS.setdefault(identity, threading.RLock())
    with lock:
        held = getattr(_HELD, "keys", set())
        if identity in held:
            yield
            return
        with directory(location, create=True) as fd:
            descriptor = open_lock_file(fd, digest + ".lock")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                _HELD.keys = held | {identity}
                try:
                    yield
                finally:
                    _HELD.keys = held
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)


def serialized_worker_creation(function):
    @wraps(function)
    def wrapped(self, *args, **kwargs):
        key = str(kwargs.get("idempotency_key", "") or "").strip()
        if not key:
            return function(self, *args, **kwargs)
        with _creation_lock(Path(self.project_root), key):
            return function(self, *args, **kwargs)
    return wrapped
