"""Anchored POSIX filesystem primitives for explicit package/store roots."""
from __future__ import annotations

from contextlib import contextmanager, suppress
import os
from pathlib import Path
import stat
from typing import Iterator
from uuid import uuid4

from .models import SkillError, resource_path


def _child_directory(parent: int, name: str, *, create: bool) -> int:
    created = False
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            pass
    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        if created:
            # Restore only owner access needed for newly created storage paths.
            os.fchmod(child, 0o700)
            os.fsync(child)
            os.fsync(parent)
        return child
    except BaseException:
        os.close(child)
        raise


@contextmanager
def directory(path: Path, *, create: bool = False) -> Iterator[int]:
    """Walk every path component without following links; caller authorizes root.

    Callers using platform aliases such as macOS /tmp must explicitly authorize
    their canonical root before calling. This module never discovers permissions.
    """
    if os.name != "posix":
        raise SkillError("unsupported_platform", "Anchored Skill storage currently requires POSIX.")
    path = Path(path).expanduser().absolute()
    if ".." in path.parts:
        raise SkillError("unsafe_path", "Explicit roots may not contain parent traversal.")
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.parts[1:]:
            child = _child_directory(fd, part, create=create)
            os.close(fd)
            fd = child
        yield fd
    except OSError as exc:
        raise SkillError("filesystem_unavailable", "The authorized Skill directory is unavailable or unsafe.") from exc
    finally:
        os.close(fd)


@contextmanager
def subdirectory(root_fd: int, relative: str, *, create: bool = False) -> Iterator[int]:
    resource_path(relative)
    fd = os.dup(root_fd)
    try:
        for part in relative.split("/"):
            child = _child_directory(fd, part, create=create)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def open_lock_file(fd: int, name: str, *, create: bool = True) -> int:
    """Open one stable lock inode; caller owns flock and descriptor cleanup.

    Concurrent O_CREAT|O_NOFOLLOW opens of a missing file can fail with ENOENT
    on macOS. Elect one creator with O_EXCL, then open an existing file without
    O_CREAT. Never unlink, replace or retry a disappearing lock: that could split
    callers across different inodes. Missing read-path locks stay missing.
    """
    if "/" in resource_path(name):
        raise SkillError("unsafe_path", "Expected one lock file path component.")
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        try:
            lock = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        except FileExistsError:
            lock = os.open(name, flags, dir_fd=fd)
    else:
        lock = os.open(name, flags, dir_fd=fd)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SkillError("unsafe_file", "Lock must be a singly linked regular file.")
        return lock
    except BaseException:
        os.close(lock)
        raise


@contextmanager
def exclusive_file_lock(fd: int, name: str, *, create: bool = True) -> Iterator[None]:
    """Hold a blocking exclusive lock on the anchored file for the caller's operation."""
    import fcntl

    lock = open_lock_file(fd, name, create=create)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        os.close(lock)


def regular_file(fd: int, name: str, *, maximum: int) -> tuple[bytes, os.stat_result]:
    file_fd = os.open(_file_name(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file_fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise SkillError("unsafe_file", "Package resources must be singly linked regular files.")
        if before.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
            raise SkillError("unsafe_file", "Special permission bits are not supported.")
        if before.st_size > maximum:
            raise SkillError("package_limit", "A Skill resource exceeds its size limit.")
        data = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
        def identity(item):
            return (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        if len(data) > maximum or len(data) != before.st_size or identity(before) != identity(after):
            raise SkillError("source_changed", "A Skill resource changed while being captured.")
        return data, before


def _file_name(name: str) -> str:
    if "/" in resource_path(name):
        raise SkillError("unsafe_path", "Expected one file path component.")
    return name


def _create_file(fd: int, name: str, mode: int) -> int:
    return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)


def _write_and_sync(target: int, data: bytes, mode: int) -> None:
    with os.fdopen(target, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())


def write_new(fd: int, name: str, data: bytes, *, mode: int = 0o600) -> None:
    target = _create_file(fd, _file_name(name), mode)
    _write_and_sync(target, data, mode)


def replace_file(fd: int, name: str, data: bytes, *, mode: int = 0o600) -> None:
    """Publish complete bytes inside the locked directory and sync the new entry."""
    _file_name(name)
    temporary = ".replace-" + uuid4().hex
    target = _create_file(fd, temporary, mode)
    try:
        _write_and_sync(target, data, mode)
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
    except BaseException:
        # Only a successful exclusive create gives this call a file to remove.
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=fd)
        raise
    os.fsync(fd)
