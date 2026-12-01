"""Prepare a real checkout for the existing workspace-to-project binding.

The receipt belongs to one entry request. Only the thread that started Git
signals it. A file lease also survives a web restart while Git still holds it.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, closing, suppress
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

from ._trusted_system_executable import open_verified_executable, resolve_trusted_system_git
from .project_import import ProjectImportError
from .project_registry import get_default_registry_path
from .repository_snapshot import RepositorySnapshotError, inspect_repository_git
from .service import service_state_dir, task_input_state_dir
from .skills.filesystem import directory, exclusive_file_lock, open_lock_file, regular_file, replace_file


_SLOTS = threading.BoundedSemaphore(3)
_DEADLINE = 300
_ACTIVE = {"starting", "cloning", "verifying"}
_PROGRESS = re.compile(rb"(Receiving objects|Resolving deltas|Updating files|Checking out files):\s*(\d{1,3})%")


def _error(code: str, message: str) -> ProjectImportError:
    return ProjectImportError(code, message)


def _text(value, maximum):
    return isinstance(value, str) and len(value) <= maximum and all(char.isprintable() for char in value)


def _source(value: str) -> str:
    if not _text(value, 2048) or not value:
        raise _error("invalid_clone_source", "Choose a Git repository or a credential-free HTTPS repository URL.")
    if Path(value).is_absolute():
        return str(Path(value).resolve())
    # Only the host configuration can extend the network destinations. Git gets
    # this exact URL, with user/system rewrites, proxies and redirects disabled.
    hosts = {h.strip().lower() for h in os.environ.get("GOODTEAM_PROJECT_GIT_HOSTS", "github.com").split(",")}
    try:
        url = urlsplit(value)
        parts = url.path.strip("/").split("/")
        valid = (url.scheme == "https" and url.netloc.lower() in hosts and url.hostname
                 and url.username is None and url.password is None and not url.query and not url.fragment
                 and (url.port is None or 0 < url.port < 65536)
                 and len(parts) >= 2 and all(re.fullmatch(r"[\w.-]+", p, re.ASCII)
                                             and p not in {".", ".."} for p in parts))
    except ValueError:
        valid = False
    if not valid:
        raise _error("invalid_clone_source", "Use a credential-free HTTPS repository on an allowed Git host.")
    return f"https://{url.netloc.lower()}/{'/'.join(parts)}"


def _target(workspace: Path, value: str) -> Path:
    if not _text(value, 4096):
        raise _error("invalid_clone_root", "Choose an absolute destination with an existing parent directory.")
    path = Path(value)
    if not path.is_absolute() or not path.name or ".." in path.parts or ".git" in [p.casefold() for p in path.parts]:
        raise _error("invalid_clone_root", "Choose an absolute destination with a new directory name.")
    try:
        target = path.parent.resolve(strict=True) / path.name
    except (OSError, RuntimeError):
        raise _error("invalid_clone_root", "The destination parent directory is unavailable.") from None
    control_roots = {
        workspace.resolve(), Path(os.getenv("GOODTEAM_HOME") or Path.home() / ".goodteam").expanduser().resolve(),
        service_state_dir().resolve(), task_input_state_dir().resolve(), get_default_registry_path(),
    }
    if any(target.is_relative_to(control) or control.is_relative_to(target) for control in control_roots):
        raise _error("project_workspace_not_isolated", "Choose a destination outside GoodTeam's control directories.")
    return target


def _identity(fd):
    st = os.fstat(fd)
    return {"device": st.st_dev, "inode": st.st_ino}


def _load(fd):
    try:
        data, _ = regular_file(fd, "clone.json", maximum=16384)
    except FileNotFoundError:
        return None
    return json.loads(data)


def _save(fd, receipt):
    replace_file(fd, "clone.json", json.dumps(receipt, ensure_ascii=False).encode("utf-8"))


def _update(fd, **changes):
    with exclusive_file_lock(fd, "receipt.lock"):
        receipt = _load(fd)
        receipt.update(changes)
        _save(fd, receipt)
        return receipt


def _try_lease(fd):
    lease = open_lock_file(fd, "run.lock")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lease
    except BlockingIOError:
        os.close(lease)
        return None


def _record_dir(workspace, request_id):
    if not _text(request_id, 256) or not request_id:
        raise _error("invalid_clone_request", "A workspace entry request ID is required.")
    return Path(workspace).resolve() / "state" / "project-clones" / hashlib.sha256(request_id.encode()).hexdigest()


def clone_status(workspace: Path, request_id: str, *, cancel: bool = False, persist: bool = True) -> dict:
    record = _record_dir(workspace, request_id)
    if not record.is_dir():
        raise _error("clone_not_found", "This clone request was not found.")
    with directory(record) as fd, exclusive_file_lock(fd, "receipt.lock"):
        receipt = _load(fd)
        if receipt is None:
            raise _error("clone_not_found", "This clone request was not found.")
        if receipt["status"] in _ACTIVE:
            lease = _try_lease(fd)
            if lease is not None:
                try:
                    # A restart can recover a checkout already published.
                    # A stop before publication leaves only private staging.
                    if receipt["status"] == "verifying" and _published(receipt):
                        try:
                            receipt.update(_checkout_result(receipt))
                        except Exception:
                            receipt.update(status="failed", error="clone_verification_failed")
                    else:
                        receipt.update(status="interrupted", error="clone_interrupted")
                finally:
                    os.close(lease)
            elif cancel:
                receipt["stop_requested"] = True
            else:
                return receipt
            if persist:
                _save(fd, receipt)
        return receipt


def clone_parameters(workspace: Path, source: str, root: str, branch: str = "") -> dict:
    source = _source(source)
    target = _target(workspace, root)
    if not _text(branch, 240) or branch.startswith("-"):
        raise _error("invalid_clone_branch", "The requested branch is invalid.")
    if source.startswith("/") and target.is_relative_to(source):
        raise _error("invalid_clone_root", "Choose a destination outside the source repository.")
    return {"source": source, "root": str(target), "requested_branch": branch}


def start_clone(workspace: Path, request_id: str, source: str, root: str, branch: str = "", *, retry=False) -> dict:
    """Replaying the same immutable input observes the original execution."""
    binding = clone_parameters(workspace, source, root, branch)
    target = Path(binding["root"])
    record = _record_dir(workspace, request_id)
    with directory(record, create=True) as fd, exclusive_file_lock(fd, "receipt.lock"):
        receipt = _load(fd)
        if receipt is not None:
            if any(receipt[key] != value for key, value in binding.items()):
                raise _error("clone_request_conflict", "This request already identifies a different repository or destination.")
            if not retry or receipt["status"] not in {"failed", "cancelled", "interrupted"}:
                return receipt
        if not _SLOTS.acquire(blocking=False):
            raise _error("clone_capacity", "Other clones are running. Retry when one finishes.")
        lease = None
        try:
            lease = _try_lease(fd)
            if lease is None:
                raise _error("clone_busy", "The original clone is still running.")
            with directory(target.parent) as parent:
                if receipt is None:
                    receipt = {**binding, "request_id": request_id, "parent_identity": _identity(parent),
                               "root_identity": None, "revision": None, "branch": None}
                elif receipt["parent_identity"] != _identity(parent):
                    raise _error("clone_root_changed", "The selected parent directory has changed.")
                elif receipt.get("staging_identity") is not None:
                    _cleanup_staging(parent, receipt["attempt_id"], receipt["staging_identity"])
            receipt.update(status="starting", attempt_id=uuid4().hex, stop_requested=False, progress=None, error=None,
                           root_identity=None, staging_identity=None, revision=None, branch=None)
            _save(fd, receipt)
            thread = threading.Thread(target=_run, args=(record, lease, receipt), name="project-clone", daemon=True)
            thread.start()
        except BaseException:
            if lease is not None:
                os.close(lease)
            _SLOTS.release()
            raise
        return receipt


def _rename_new(source_fd, source_name, destination_fd, destination_name):
    # The checkout and destination share a filesystem. An exclusive rename
    # protects even an empty directory created by another process meanwhile.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = getattr(libc, "renameatx_np", None)
        no_replace = 0x04  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        rename = getattr(libc, "renameat2", None)
        no_replace = 0x01  # RENAME_NOREPLACE
    else:
        rename = None
    if rename is None:
        raise _error("clone_verification_failed", "This filesystem cannot publish a clone without replacing a destination.")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source_name), destination_fd, os.fsencode(destination_name), no_replace):
        if ctypes.get_errno() in {errno.EEXIST, errno.ENOTEMPTY}:
            raise _error("clone_destination_exists", "The destination already exists.")
        raise _error("clone_verification_failed", "The verified checkout could not be published safely.")


def _directory_identity(parent, name):
    stat = os.stat(name, dir_fd=parent, follow_symlinks=False)
    return {"device": stat.st_dev, "inode": stat.st_ino}


def _published(receipt):
    target = Path(receipt["root"])
    with suppress(OSError):
        info = target.stat(follow_symlinks=False)
        return {"device": info.st_dev, "inode": info.st_ino} == receipt["root_identity"]
    return False


def _remove_directory_at(parent_fd, name):
    libc = ctypes.CDLL(None, use_errno=True)
    unlinkat = getattr(libc, "unlinkat", None)
    if unlinkat is None:
        raise OSError(errno.ENOTSUP, "unlinkat is unavailable")
    unlinkat.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
    unlinkat.restype = ctypes.c_int
    if unlinkat(parent_fd, os.fsencode(name), 0x200):  # AT_REMOVEDIR
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _cleanup_staging(parent, attempt_id, identity):
    # Keep the staging directory open while removing its private checkout.
    # Never recursively reopen the staging path or remove a replacement.
    staging_name = ".goodteam-clone-" + attempt_id
    with suppress(OSError):
        staging_fd = os.open(staging_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if _identity(staging_fd) != identity:
                return
            if shutil.rmtree.avoids_symlink_attacks:
                shutil.rmtree("checkout", dir_fd=staging_fd)
            _remove_directory_at(parent, staging_name)
        finally:
            os.close(staging_fd)


def _run(record, lease, receipt):
    target = Path(receipt["root"])
    try:
        with directory(record) as fd:
            try:
                with directory(target.parent) as parent, ExitStack() as opened:
                    if _identity(parent) != receipt["parent_identity"]:
                        raise _error("clone_root_changed", "The destination parent changed.")
                    try:
                        os.stat(target.name, dir_fd=parent, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        raise _error("clone_destination_exists", "The destination already exists.")

                    staging_name = ".goodteam-clone-" + receipt["attempt_id"]
                    os.mkdir(staging_name, mode=0o700, dir_fd=parent)
                    staging_fd = os.open(staging_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    opened.callback(os.close, staging_fd)
                    staging_identity = _identity(staging_fd)
                    try:
                        os.mkdir("checkout", mode=0o700, dir_fd=staging_fd)
                        dest = os.open("checkout", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=staging_fd)
                        opened.callback(os.close, dest)
                        identity = _identity(dest)
                        _update(fd, status="cloning", staging_identity=staging_identity)

                        def observe(progress=None):
                            current = _update(fd, progress=progress) if progress is not None else _load(fd)
                            if current["stop_requested"]:
                                raise _error("clone_cancelled", "The clone was stopped.")

                        observe()
                        _transfer(receipt, dest, lease, observe)
                        staging_root = target.parent / staging_name / "checkout"
                        outcome = _checkout_result({**receipt, "root": str(staging_root), "root_identity": identity})
                        with directory(target.parent) as current_parent, exclusive_file_lock(fd, "receipt.lock"):
                            result = _load(fd)
                            if result["stop_requested"]:
                                raise _error("clone_cancelled", "The clone was stopped.")
                            if (_identity(current_parent) != receipt["parent_identity"]
                                    or _directory_identity(parent, staging_name) != staging_identity
                                    or _directory_identity(staging_fd, "checkout") != identity):
                                raise _error("clone_root_changed", "The destination or checkout directory changed.")
                            result.update(status="verifying", root_identity=identity)
                            _save(fd, result)
                            _rename_new(staging_fd, "checkout", parent, target.name)
                            result.update(outcome, staging_identity=None)
                            _save(fd, result)
                    finally:
                        _cleanup_staging(parent, receipt["attempt_id"], staging_identity)
            except Exception as exc:
                code = exc.code if isinstance(exc, ProjectImportError) else "clone_verification_failed"
                _update(fd, status="cancelled" if code == "clone_cancelled" else "failed", error=code)
    finally:
        os.close(lease)
        _SLOTS.release()


def _checkout_result(receipt):
    try:
        git = inspect_repository_git(Path(receipt["root"]), receipt["root_identity"], expected_origin=receipt["source"])
    except RepositorySnapshotError as exc:
        if exc.code == "repository_origin_changed":
            raise _error("clone_source_changed", "The checkout's Git source changed before registration.") from None
        raise _error("clone_verification_failed", "The completed checkout could not be verified.") from None
    if (git["state"] != "valid_head"
            or (receipt["requested_branch"] and git["branch"] != receipt["requested_branch"])):
        raise _error("clone_revision_unavailable", "The requested checkout has no verified branch and commit.")
    return {"status": "cloned", "revision": git["head_sha"], "branch": git["branch"], "error": None}


def verified_clone_root(workspace: Path, request_id: str, *, receipt: dict | None = None) -> Path:
    """Resolve only the host's completed receipt at project binding time."""
    if receipt is None:
        receipt = clone_status(workspace, request_id)
    if receipt["status"] != "cloned":
        raise _error("clone_not_ready", "Wait for the verified checkout before registering the project.")
    observed = _checkout_result(receipt)
    if (observed["revision"], observed["branch"]) != (receipt["revision"], receipt["branch"]):
        raise _error("clone_revision_changed", "The checkout's branch or commit changed before project registration.")
    return Path(receipt["root"])


def _transfer(receipt, dest_fd: int, lease: int, observe: Callable) -> None:
    source = receipt["source"]
    root = Path(receipt["root"])
    binary, system_path, identity = resolve_trusted_system_git(root)
    local = source.startswith("/")
    args = [binary, "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
            "-c", "http.followRedirects=false", "-c", "http.proxy=", "-c", "credential.useHttpPath=true"]
    if not local and sys.platform == "darwin":
        args += ["-c", "credential.helper=osxkeychain"]
    args += ["clone", "--no-recurse-submodules", "--template=", "--progress"]
    if local:
        # Native local copy avoids starting an upload-pack configured by the source.
        src = Path(source)
        git_dir = src / ".git" if (src / ".git").exists() else src
        if (not git_dir.is_dir() or git_dir.is_symlink() or (git_dir / "commondir").exists()
                or os.path.lexists(git_dir / "objects" / "info" / "alternates")):
            raise _error("invalid_clone_source", "Choose a self-contained local Git repository.")
        args += ["--local", "--no-hardlinks"]
    if receipt["requested_branch"]:
        args += ["--branch", receipt["requested_branch"]]
    env = {"PATH": system_path, "LC_ALL": "C", "HOME": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "file" if local else "https",
           "GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(root.parent)}
    with ExitStack() as stack:
        verified = open_verified_executable(binary, identity)
        stack.callback(os.close, verified)
        # Darwin exposes a directory FD as a character device under /dev/fd.
        # Enter the pinned directory in a fresh interpreter before execing Git.
        enter_dir = "import os,sys; os.fchdir(int(sys.argv[1])); os.execv(sys.argv[2], sys.argv[2:])"
        process = subprocess.Popen([sys.executable, "-I", "-S", "-c", enter_dir, str(dest_fd), *args, "--", source, "."], env=env,
                                   pass_fds=(dest_fd, lease), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, start_new_session=True)
        try:
            with closing(process.stderr), selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                deadline = time.monotonic() + _DEADLINE
                diagnostics = b""
                progress = None
                while selector.get_map() or process.poll() is None:
                    observe()
                    if time.monotonic() >= deadline:
                        raise _error("clone_timeout", "Git exceeded the clone time limit.")
                    for key, _ in selector.select(0.2):
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(key.fd)
                            continue
                        diagnostics = (diagnostics + chunk)[-8192:]
                        matches = _PROGRESS.findall(diagnostics)
                        if matches:
                            name, percent = matches[-1]
                            latest = {"phase": name.decode(), "percent": min(int(percent), 100)}
                            if latest != progress:
                                observe(latest)
                                progress = latest
                if process.returncode:
                    auth = any(marker in diagnostics.lower() for marker in (
                        b"authentication failed", b"could not read username", b"terminal prompts disabled",
                        b"returned error: 401", b"returned error: 403"))
                    raise _error("clone_auth_required" if auth else "clone_failed", "Git could not clone the repository.")
        finally:
            if process.poll() is None:
                # Let Git remove its incomplete checkout before allowing a retry.
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
