"""Descriptor-relative filesystem operations for project import and readiness."""

import errno
import logging
import os
import secrets


FileIdentity = tuple[int, int]


def open_directory_at(parent_fd: int, name: str, *, create: bool) -> int | None:
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    if create:
        try:
            os.mkdir(name, mode=0o755, dir_fd=parent_fd)
        except FileExistsError:
            pass
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            return None
        raise


def descriptor_identity(descriptor: int) -> FileIdentity:
    stat_result = os.fstat(descriptor)
    return stat_result.st_dev, stat_result.st_ino


def entry_identity(directory_fd: int, name: str) -> FileIdentity:
    stat_result = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    return stat_result.st_dev, stat_result.st_ino


def unlink_if_descriptor(
    directory_fd: int,
    name: str,
    expected_descriptor: int,
    *,
    logger: logging.Logger,
    restore_foreign: bool = True,
) -> None:
    quarantine_name = f".{name}.{secrets.token_hex(16)}.quarantine"
    try:
        os.rename(
            name,
            quarantine_name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
    except FileNotFoundError:
        return
    try:
        quarantined_identity = entry_identity(directory_fd, quarantine_name)
    except FileNotFoundError as exc:
        raise OSError(
            errno.ENOTDIR,
            f"Quarantined entry disappeared: {name}",
        ) from exc
    if quarantined_identity == descriptor_identity(expected_descriptor):
        try:
            os.unlink(quarantine_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        return
    if restore_foreign:
        try:
            os.link(
                quarantine_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except OSError:
            pass
    logger.warning(
        "Preserved foreign replacement as %s",
        quarantine_name,
    )
