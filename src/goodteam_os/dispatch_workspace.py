"""[INPUT]: 项目 Git 工作树或只读目录、文件限制和派工身份。
[OUTPUT]: 隔离工作区、源代码快照和集成证据。
[POS]: 派工前捕获项目文件，排除 GoodTeam 运行时目录。
[PROTOCOL]: Update this header on change, then check AGENTS.md

Retained, isolated Git workspaces for direct dispatch.

Callers hold ``dispatch_workspace_lock`` across preparation, execution and
integration. The source checkout is only inspected; raw file bytes, its original
index and HEAD are captured before any worker starts. Unsupported captures fail
closed instead of producing an incomplete baseline.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from goodteam_os.memory_storage import read_bytes, role_lock
from goodteam_os._repository_content_policy import reject_sensitive_path
from goodteam_os.repository_access import (
    DEFAULT_IGNORED_DIRECTORIES, AnchoredRepository, RepositoryAccessError, canonical_relative_path,
)
from goodteam_os.repository_snapshot import (
    SnapshotLimits,
    _absolute_root,
    _canonical_json,
    _expected_root_identity,
    _open_verified_executable,
    _parse_index_records,
    _trusted_git_executable,
    inspect_repository_git,
)
from goodteam_os.skills.filesystem import directory


DIRECTORY_SNAPSHOT_SCHEMA = "dispatch_directory_snapshot.v1"
WEB_SEARCH_RETIRED = "web_search_retired"


class DispatchWorkspaceError(ValueError):
    """A workspace could not be completely and safely captured or integrated."""


class DispatchGitOutputLimitError(DispatchWorkspaceError):
    """A successful Git command exceeded the caller's output read limit."""


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", value):
        raise DispatchWorkspaceError("Invalid dispatch run or job identity.")
    return value


def dispatch_artifact_root(project_root: Path, run_id: str) -> Path:
    from goodteam_os.service import service_state_dir

    root = _absolute_root(project_root)
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:24]
    return service_state_dir().expanduser().resolve() / "dispatch-workspaces" / key / _identifier(run_id)


@contextmanager
def dispatch_workspace_lock(project_root: Path, run_id: str, *, artifact_root: Path | None = None):
    root = _artifact_root(project_root, run_id, artifact_root)
    with role_lock(root):
        yield root


def _artifact_root(project_root: Path, run_id: str, artifact_root: Path | None) -> Path:
    root = Path(artifact_root).absolute() if artifact_root is not None else dispatch_artifact_root(project_root, run_id)
    source = _absolute_root(project_root)
    if ".." in root.parts or root == source or source in root.parents:
        raise DispatchWorkspaceError("Dispatch artifacts must be outside the source checkout.")
    # Reject symlink traversal before using an existing artifact directory.
    ancestor = root
    while not ancestor.exists():
        ancestor = ancestor.parent
    before = ancestor.lstat()
    with directory(ancestor) as descriptor:
        # Other jobs publish snapshots and temporary indexes in this directory.
        # Its contents may change while its identity and permissions stay fixed.
        fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
        for current in (os.fstat(descriptor), ancestor.lstat()):
            if (not stat.S_ISDIR(current.st_mode)
                    or any(getattr(before, field) != getattr(current, field) for field in fields)):
                raise DispatchWorkspaceError("Dispatch artifact directory identity or permissions changed.")
    return root


def _git(root: Path, arguments: list[str], *, data: bytes | None = None,
         index: Path | None = None, check: bool = True,
         max_output_bytes: int = 32 * 1024 * 1024) -> subprocess.CompletedProcess:
    executable, trusted_path, identity = _trusted_git_executable(root, arguments[0])
    environment = {
        "PATH": trusted_path, "HOME": os.environ.get("HOME", ""),
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "LC_ALL": "C",
        "GIT_AUTHOR_NAME": "GoodTeam", "GIT_AUTHOR_EMAIL": "dispatch@goodteam.invalid",
        "GIT_COMMITTER_NAME": "GoodTeam", "GIT_COMMITTER_EMAIL": "dispatch@goodteam.invalid",
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+0000", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+0000",
    }
    if index is not None:
        environment["GIT_INDEX_FILE"] = str(index)
    command = [executable, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
               "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", "-c", "protocol.allow=never",
               "-c", "protocol.file.allow=always", "-c", "submodule.recurse=false", "--no-pager", *arguments]
    descriptor = _open_verified_executable(executable, identity, arguments[0])
    try:
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                result = subprocess.run(command, cwd=root, env=environment, input=data,
                                        stdout=stdout, stderr=stderr, timeout=60, check=False)
            except subprocess.TimeoutExpired as exc:
                raise DispatchWorkspaceError("Dispatch Git operation timed out.") from exc
            if stdout.tell() + stderr.tell() > max_output_bytes:
                if result.returncode:
                    # A real Git failure is never an optional-preview limit.
                    stderr.seek(0)
                    detail = os.fsdecode(stderr.read(1000))
                    raise DispatchWorkspaceError(f"Dispatch Git {arguments[0]} failed: {detail}")
                raise DispatchGitOutputLimitError("Dispatch Git operation exceeded its output limit.")
            stdout.seek(0)
            stderr.seek(0)
            result.stdout, result.stderr = stdout.read(), stderr.read()
    finally:
        os.close(descriptor)
    if check and result.returncode:
        raise DispatchWorkspaceError(f"Dispatch Git {arguments[0]} failed: {os.fsdecode(result.stderr)[:1000]}")
    return result


def _read_git(root: Path, arguments: list[str], *, max_output_bytes: int = 32 * 1024 * 1024) -> bytes:
    return _git(root, arguments, max_output_bytes=max_output_bytes).stdout


def _metadata_path(path: str) -> bool:
    return ".goodteam" in Path(path).parts or ".git" in Path(path).parts


def _read_file(repository: AnchoredRepository, path: str, limits: SnapshotLimits):
    try:
        parent = repository._open_directory(str(Path(path).parent) if "/" in path else "")
    except RepositoryAccessError as exc:
        if exc.code == "context_path_rejected" and str(exc).startswith("Repository path does not exist:"):
            raise FileNotFoundError(path) from exc
        raise
    try:
        before = os.stat(Path(path).name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise DispatchWorkspaceError(f"Unsupported nonregular dispatch file: {path}")
        result = repository.read_bytes(path, max_bytes=limits.max_file_bytes)
        after = os.stat(Path(path).name, dir_fd=parent, follow_symlinks=False)
        fields = ("st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(before, field) != getattr(after, field) for field in fields) or result.truncated:
            raise DispatchWorkspaceError(f"Dispatch file changed or exceeded its capture limit: {path}")
        return result.data, "100755" if before.st_mode & 0o111 else "100644"
    finally:
        os.close(parent)


def _capture(root: Path, limits: SnapshotLimits, *, expected_identity=None, extra_paths=(), original=False):
    limits.validate()
    with AnchoredRepository(root, expected_identity=expected_identity) as repository:
        if os.fsdecode(_read_git(root, ["rev-parse", "--show-toplevel"]).strip()) != str(root):
            raise DispatchWorkspaceError("Dispatch source must be the Git worktree root.")
        stage = _read_git(root, ["ls-files", "--stage", "-z"])
        records = _parse_index_records(stage)
        for record in records:
            if record["stage"] != 0 or record["mode"] not in {"100644", "100755"}:
                raise DispatchWorkspaceError("Dispatch requires a merged index containing only regular files.")
        paths = {str(record["path"]) for record in records} | set(extra_paths)
        # pnpm can put its content-addressed dependency store in a new project.
        # It is generated cache, even before the Worker adds a Git ignore rule.
        # Keep tracked and retained-baseline paths above; only omit new cache.
        for raw_path in _read_git(root, ["ls-files", "--others", "--exclude-standard", "-z"]).split(b"\0"):
            if not raw_path:
                continue
            name = os.fsdecode(raw_path)
            # Git can report nested runtime repos as directory names ending in a slash.
            if _metadata_path(name):
                continue
            name = canonical_relative_path(name)
            if ".pnpm-store" not in Path(name).parts[:-1]:
                paths.add(name)
        source = {}
        if original:
            head = os.fsdecode(_read_git(root, ["rev-parse", "--verify", "HEAD^{commit}"]).strip())
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
                raise DispatchWorkspaceError("Dispatch requires an exact Git commit HEAD.")
            if _read_git(root, ["rev-parse", "--shared-index-path"]).strip():
                raise DispatchWorkspaceError("Split indexes are unsupported for dispatch capture.")
            sparse = _git(root, ["config", "--bool", "core.sparseCheckout"], check=False)
            if sparse.stdout.strip() == b"true":
                raise DispatchWorkspaceError("Sparse worktrees are unsupported for dispatch capture.")
            head_files = _read_git(root, ["ls-tree", "-r", "-z", head])
            for item in head_files.split(b"\0"):
                if not item:
                    continue
                metadata, raw_path = item.split(b"\t", 1)
                if metadata.split(b" ", 1)[0] not in {b"100644", b"100755"}:
                    raise DispatchWorkspaceError("Dispatch requires regular tracked files; submodules and symlinks are unsupported.")
                paths.add(canonical_relative_path(os.fsdecode(raw_path)))
            index_path = Path(os.fsdecode(_read_git(root, ["rev-parse", "--git-path", "index"]).strip()))
            if not index_path.is_absolute():
                index_path = root / index_path
            with AnchoredRepository(index_path.parent) as index_repository:
                captured_index = index_repository.read_bytes(index_path.name, max_bytes=32 * 1024 * 1024)
            if captured_index.truncated:
                raise DispatchWorkspaceError("Dispatch index exceeded its capture limit.")
            source = {"original_head": head, "original_index": captured_index.data}
        files, total = {}, 0
        for path in sorted(paths):
            if _metadata_path(path):
                continue
            try:
                content, mode = _read_file(repository, path, limits)
            except FileNotFoundError:
                continue
            total += len(content)
            if len(files) >= limits.max_files or total > limits.max_total_bytes:
                raise DispatchWorkspaceError("Dispatch capture exceeded its file or total byte limit.")
            files[path] = {"data": content, "mode": mode}
        repository.verify_root()
        return {"files": files, "index_entries": stage, **source}


def _file_manifest(capture):
    return {path: {"mode": value["mode"], "sha256": hashlib.sha256(value["data"]).hexdigest(),
                   "size": len(value["data"])} for path, value in capture["files"].items()}


def _capture_identity(capture):
    return {"files": _file_manifest(capture), "index_entries": hashlib.sha256(capture["index_entries"]).hexdigest(),
            "head": capture.get("original_head"),
            "index": hashlib.sha256(capture.get("original_index", b"")).hexdigest()}


def _overlay(root: Path, capture):
    for path, value in capture["files"].items():
        destination = root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(value["data"])
        destination.chmod(0o755 if value["mode"] == "100755" else 0o644)


def _raw_commit(root: Path, capture, parent: str, artifact_root: Path) -> str:
    descriptor, filename = tempfile.mkstemp(prefix="raw-index-", dir=artifact_root)
    os.close(descriptor)
    index = Path(filename)
    index.unlink()  # Git requires a nonexistent or valid index, not an empty file.
    try:
        _git(root, ["read-tree", "--empty"], index=index)
        with tempfile.TemporaryDirectory(prefix="raw-blobs-", dir=artifact_root) as blobs:
            inputs = []
            for number, value in enumerate(capture["files"].values()):
                path = Path(blobs) / str(number)
                path.write_bytes(value["data"])
                # Git's --stdin-paths accepts its C/octal path quoting. Quote
                # every byte so even newlines and non-UTF8 artifact paths work.
                inputs.append(b'"' + b"".join(f"\\{byte:03o}".encode() for byte in os.fsencode(path)) + b'"\n')
            oids = _git(root, ["hash-object", "-w", "--no-filters", "--stdin-paths"], data=b"".join(inputs)).stdout.splitlines()
        if len(oids) != len(capture["files"]):
            raise DispatchWorkspaceError("Git did not retain every raw snapshot file.")
        rows = [value["mode"].encode() + b" " + oid + b"\t" + os.fsencode(path) + b"\0"
                for (path, value), oid in zip(capture["files"].items(), oids, strict=True)]
        _git(root, ["update-index", "-z", "--index-info"], data=b"".join(rows), index=index)
        tree = _git(root, ["write-tree"], index=index).stdout.strip().decode("ascii")
        return _git(root, ["commit-tree", tree, "-p", parent, "-m", "GoodTeam raw dispatch snapshot"]).stdout.strip().decode("ascii")
    finally:
        index.unlink(missing_ok=True)


def _git_path(root: Path, name: str) -> Path:
    value = Path(os.fsdecode(_read_git(root, ["rev-parse", "--git-path", name]).strip()))
    return value if value.is_absolute() else root / value


def _import_retained_commit(repository: Path, source: Path, commit: str):
    # Only old retained clones need object import; new tasks already share Git.
    if _git_path(repository, "objects").resolve() != _git_path(source, "objects").resolve():
        _git(repository, ["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", str(source), commit])


def _worktree(source: Path, destination: Path, commit: str, *, repository: Path):
    _import_retained_commit(repository, source, commit)
    # Same project repository/object store; HEAD and index belong to this task.
    _git(repository, ["worktree", "add", "--quiet", "--detach", "--no-checkout", str(destination), commit])


def _git_identity(root: Path):
    value = (root / ".git").lstat()
    if stat.S_ISDIR(value.st_mode):
        if os.fsdecode(_read_git(root, ["rev-parse", "--absolute-git-dir"]).strip()) != str(root / ".git"):
            raise DispatchWorkspaceError("Dispatch workspace no longer owns its Git directory.")
        if os.fsdecode(_read_git(root, ["rev-parse", "--show-toplevel"]).strip()) != str(root):
            raise DispatchWorkspaceError("Dispatch workspace no longer owns its worktree.")
        common = Path(os.fsdecode(_read_git(root, ["rev-parse", "--git-common-dir"]).strip()))
        if not common.is_absolute():
            common = root / common
        if common != root / ".git" or (root / ".git/objects/info/alternates").exists():
            raise DispatchWorkspaceError("Dispatch workspace must have independent Git metadata and objects.")
        return {"device": value.st_dev, "inode": value.st_ino}
    if not stat.S_ISREG(value.st_mode):
        raise DispatchWorkspaceError("Dispatch workspace must be a linked Git worktree.")
    gitdir = Path(os.fsdecode(_read_git(root, ["rev-parse", "--absolute-git-dir"]).strip()))
    common = Path(os.fsdecode(_read_git(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()))
    if (gitdir.parent != common / "worktrees"
            or (gitdir / "gitdir").read_text().strip() != str(root / ".git")
            or os.fsdecode(_read_git(root, ["rev-parse", "--show-toplevel"]).strip()) != str(root)):
        raise DispatchWorkspaceError("Dispatch worktree registration changed.")
    info = gitdir.stat()
    return {"device": value.st_dev, "inode": value.st_ino,
            "gitdir": str(gitdir), "common": str(common),
            "gitdir_device": info.st_dev, "gitdir_inode": info.st_ino}


def _tree_capture(root: Path, tree: str, limits: SnapshotLimits):
    # Read Git's merged objects, not a checkout filtered by shared attributes.
    files, total = {}, 0
    for row in _read_git(root, ["ls-tree", "-r", "-z", tree]).split(b"\0"):
        if not row:
            continue
        metadata, raw = row.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        path = canonical_relative_path(os.fsdecode(raw))
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise DispatchWorkspaceError("Dispatch integration requires regular source files.")
        data = _read_git(root, ["cat-file", "blob", oid.decode("ascii")], max_output_bytes=limits.max_file_bytes)
        total += len(data)
        if len(files) >= limits.max_files or total > limits.max_total_bytes:
            raise DispatchWorkspaceError("Dispatch integration exceeded its retained source size.")
        files[path] = {"data": data, "mode": mode.decode("ascii")}
    return {"files": files}


def _write_json(path: Path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(_canonical_json(value) + b"\n")
    temporary.replace(path)


class DispatchWorkspace:
    result_identity_field = "result_commit"

    def __init__(self, artifact_root: Path, metadata: dict, limits: SnapshotLimits):
        self.artifact_root, self.metadata, self.limits = artifact_root, metadata, limits

    def workspace(self, job_id: str) -> Path:
        if job_id not in self.metadata["jobs"]:
            raise DispatchWorkspaceError("Job does not belong to this dispatch baseline.")
        return self.artifact_root / "jobs" / hashlib.sha256(job_id.encode()).hexdigest()[:24]

    def _verify_job(self, job_id: str) -> Path:
        root = self.workspace(job_id)
        with AnchoredRepository(root, expected_identity=self.metadata["jobs"][job_id]["root_identity"]):
            if _git_identity(root) != self.metadata["jobs"][job_id]["git_identity"]:
                raise DispatchWorkspaceError("Dispatch workspace Git directory identity changed.")
        return root

    def source_head(self) -> str:
        """Read the source revision from the immutable raw snapshot commit."""
        root = self.artifact_root / "baseline"
        with AnchoredRepository(root, expected_identity=self.metadata["baseline_root_identity"]):
            if _git_identity(root) != self.metadata["baseline_git_identity"]:
                raise DispatchWorkspaceError("Retained dispatch baseline Git identity changed.")
            lineage = _read_git(root, ["rev-list", "--parents", "-n", "1", "HEAD"]).decode("ascii").split()
        if (len(lineage) != 2 or lineage[0] != self.metadata["baseline_commit"]
                or lineage[1] != self.metadata.get("original_head")):
            raise DispatchWorkspaceError("Retained dispatch source revision does not match its baseline parent.")
        return lineage[1]

    def _baseline_capture(self):
        root = self.artifact_root / "baseline"
        with AnchoredRepository(root, expected_identity=self.metadata["baseline_root_identity"]):
            if _git_identity(root) != self.metadata["baseline_git_identity"]:
                raise DispatchWorkspaceError("Retained dispatch baseline Git identity changed.")
            if _read_git(root, ["rev-parse", "HEAD^{commit}"]).strip().decode("ascii") != self.metadata["baseline_commit"]:
                raise DispatchWorkspaceError("Retained dispatch baseline commit changed.")
            captured = _capture(root, self.limits, extra_paths=self.metadata["files"])
        if _file_manifest(captured) != self.metadata["files"]:
            raise DispatchWorkspaceError("Retained dispatch baseline bytes changed.")
        index = read_bytes(self.artifact_root / "original.index", maximum=32 * 1024 * 1024)
        if index is None or hashlib.sha256(index).hexdigest() != self.metadata["original_index_sha256"]:
            raise DispatchWorkspaceError("Retained dispatch original index changed.")
        return captured

    def collect(self, job_id: str) -> dict:
        root = self._verify_job(job_id)
        first = _capture(root, self.limits, extra_paths=self.metadata["files"])
        second = _capture(root, self.limits, extra_paths=self.metadata["files"])
        if _capture_identity(first) != _capture_identity(second):
            raise DispatchWorkspaceError("Worker files changed during result collection.")
        commit = _raw_commit(root, second, self.metadata["baseline_commit"], self.artifact_root)
        result_ref = "refs/goodteam/dispatch-result" if self.metadata["schema"] == "dispatch_workspace.v1" else "refs/worktree/goodteam-result"
        _git(root, ["update-ref", result_ref, commit])
        changed = _git(root, ["diff", "--name-only", "--no-renames", "-z", self.metadata["baseline_commit"], commit]).stdout
        result = {"job_id": job_id, "baseline_commit": self.metadata["baseline_commit"],
                  "result_commit": commit, "changed_files": [os.fsdecode(path) for path in changed.split(b"\0") if path],
                  "workspace_path": str(root)}
        _write_json(self.artifact_root / f"result-{hashlib.sha256(job_id.encode()).hexdigest()[:24]}.json",
                    {**result, "files": _file_manifest(second)})
        return result

    def integrate(self, job_ids: list[str], *, expected_results: dict[str, str] | None = None,
                  retained_results: list[dict] | None = None) -> dict:
        if len(set(job_ids)) != len(job_ids):
            raise DispatchWorkspaceError("Integration job identities must be unique.")
        self._baseline_capture()
        results = [self.collect(job_id) for job_id in job_ids]
        if expected_results is not None and any(
            expected_results.get(result["job_id"]) != result["result_commit"] for result in results
        ):
            raise DispatchWorkspaceError("Dispatch result changed after verification; integration is blocked.")
        for retained in retained_results or []:
            verified = verify_dispatch_result(Path(self.metadata["project_root"]), retained)
            if verified["baseline_commit"] != self.metadata["baseline_commit"]:
                raise DispatchWorkspaceError("Retained result belongs to another frozen baseline.")
            results.append(verified)
        if len({item["job_id"] for item in results}) != len(results):
            raise DispatchWorkspaceError("Integration result identities must be unique.")
        candidate = Path(tempfile.mkdtemp(prefix="integration-", dir=self.artifact_root)) / "candidate"
        baseline = self.metadata["baseline_commit"]
        _worktree(self.artifact_root / "baseline", candidate, baseline, repository=Path(self.metadata["project_root"]))
        head = baseline
        merged_tree = _read_git(candidate, ["rev-parse", baseline + "^{tree}"]).strip().decode("ascii")
        conflicts = []
        conflicted = False
        for result in results:
            _import_retained_commit(candidate, Path(result["workspace_path"]), result["result_commit"])
            merged = _git(candidate, ["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z",
                                      head, result["result_commit"]], check=False)
            if merged.returncode not in {0, 1}:
                raise DispatchWorkspaceError(f"Dispatch integration failed: {os.fsdecode(merged.stderr)[:500]}")
            fields = merged.stdout.split(b"\0")
            merged_tree = fields[0].decode("ascii").strip()
            if merged.returncode == 1:
                conflicted = True
                conflicts = [os.fsdecode(path) for path in fields[1:] if path]
                break
            head = _read_git(candidate, ["commit-tree", merged_tree, "-p", head,
                                         "-p", result["result_commit"], "-m", "Integrate GoodTeam task result"]).strip().decode("ascii")
        # Materialize exact merged bytes without changing common Git attributes.
        _overlay(candidate, _tree_capture(candidate, merged_tree, self.limits))
        _git(candidate, ["read-tree", merged_tree])
        _git(candidate, ["update-ref", "HEAD", head])
        changed = _git(candidate, ["diff", "--name-only", "--no-renames", "-z", baseline, merged_tree]).stdout
        result = {"status": "conflicted" if conflicted else "succeeded", "candidate_path": str(candidate),
                  "candidate_commit": None if conflicted else _git(candidate, ["rev-parse", "HEAD"]).stdout.strip().decode("ascii"),
                  "baseline_commit": baseline, "original_head": self.metadata["original_head"],
                  "changed_files": [os.fsdecode(path) for path in changed.split(b"\0") if path], "conflicts": conflicts}
        _write_json(candidate.parent / "integration.json", result)
        return result


def _capture_directory(root: Path, limits: SnapshotLimits, identity: dict, *, source: bool = False):
    limits.validate()
    ignored = DEFAULT_IGNORED_DIRECTORIES | {".pnpm-store"} if source else frozenset()
    files, directories, total = {}, [], 0
    with AnchoredRepository(root, expected_identity=identity) as repository:
        entries = repository.walk(ignored_directories=ignored, max_entries=limits.max_files + 1)
        if len(entries) > limits.max_files:
            raise DispatchWorkspaceError("Directory snapshot exceeded its entry limit.")
        for entry in entries:
            if source:
                if _metadata_path(entry.path) or entry.kind not in {"file", "directory"}:
                    continue
                try:
                    reject_sensitive_path(entry.path)
                except RepositoryAccessError:
                    continue
            if entry.kind == "directory":
                directories.append(entry.path)
            elif entry.kind == "file":
                data, mode = _read_file(repository, entry.path, limits)
                total += len(data)
                if total > limits.max_total_bytes:
                    raise DispatchWorkspaceError("Directory snapshot exceeded its byte limit.")
                files[entry.path] = {"data": data, "mode": mode}
            else:
                raise DispatchWorkspaceError("The isolated directory gained an unsupported entry.")
        repository.verify_root()
    return {"files": files, "directories": sorted(directories)}


def _directory_snapshot_id(capture):
    return "sha256:" + hashlib.sha256(_canonical_json({
        "files": _file_manifest(capture), "directories": capture["directories"],
    })).hexdigest()


class DirectoryDispatchWorkspace(DispatchWorkspace):
    """Read-only input and output evidence without a source Git revision."""

    result_identity_field = "result_snapshot_id"

    def _verify_job(self, job_id):
        root = self.workspace(job_id)
        with AnchoredRepository(root, expected_identity=self.metadata["jobs"][job_id]["root_identity"]):
            pass
        return root

    def source_head(self):
        return None

    def _baseline_capture(self):
        capture = _capture_directory(self.artifact_root / "baseline", self.limits, self.metadata["baseline_root_identity"])
        if (_directory_snapshot_id(capture) != self.metadata["baseline_snapshot_id"]
                or _file_manifest(capture) != self.metadata["files"]
                or capture["directories"] != self.metadata["directories"]):
            raise DispatchWorkspaceError("Retained directory snapshot changed.")
        return capture

    def require_original_input(self, job_id):
        root = self._verify_job(job_id)
        capture = _capture_directory(root, self.limits, self.metadata["jobs"][job_id]["root_identity"])
        if _directory_snapshot_id(capture) != self.metadata["baseline_snapshot_id"]:
            raise DispatchWorkspaceError("The read-only Worker directory differs from its retained input.")

    def _result(self, job_id):
        root = self._verify_job(job_id)
        identity = self.metadata["jobs"][job_id]["root_identity"]
        current = _capture_directory(root, self.limits, identity)
        snapshot_id = _directory_snapshot_id(current)
        if _directory_snapshot_id(_capture_directory(root, self.limits, identity)) != snapshot_id:
            raise DispatchWorkspaceError("Worker directory changed during result collection.")
        before, after = self.metadata["files"], _file_manifest(current)
        changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
        changed.update(set(self.metadata["directories"]).symmetric_difference(current["directories"]))
        return {"job_id": job_id, "workspace_path": str(root), "baseline_snapshot_id": self.metadata["baseline_snapshot_id"],
                "result_snapshot_id": snapshot_id, "changed_files": sorted(changed)}

    def collect(self, job_id):
        result = self._result(job_id)
        _write_json(self._receipt_path(job_id), result)
        return result

    def _receipt_path(self, job_id):
        return self.artifact_root / f"result-{hashlib.sha256(job_id.encode()).hexdigest()[:24]}.json"

    def verify_result(self, result):
        job_id = _identifier(result["job_id"])
        raw = read_bytes(self._receipt_path(job_id))
        current = self._result(job_id)
        if raw is None or json.loads(raw) != current or any(result.get(k) != v for k, v in current.items()):
            raise DispatchWorkspaceError("Retained directory result differs from its published receipt.")
        return current


def _prepare_directory_workspace(root, project_root, identity, run_id, job_ids, limits, capture, *, git_state, baseline_from=None):
    metadata = {"schema": DIRECTORY_SNAPSHOT_SCHEMA, "run_id": run_id, "project_root": str(project_root),
                "source_root_identity": identity, "source_git_state": git_state, "jobs": {},
                "baseline_snapshot_id": _directory_snapshot_id(capture), "files": _file_manifest(capture),
                "directories": capture["directories"],
                "exclusion_policy": ["runtime and dependency directories", "sensitive paths", "nonregular entries"],
                **({"baseline_from": baseline_from} if baseline_from else {})}

    def materialize(destination):
        destination.mkdir(parents=True)
        for path in capture["directories"]:
            (destination / path).mkdir(parents=True, exist_ok=True)
        _overlay(destination, capture)
        return _expected_root_identity(destination, None)

    metadata["baseline_root_identity"] = materialize(root / "baseline")
    workspace = DirectoryDispatchWorkspace(root, metadata, limits)
    for job_id in job_ids:
        metadata["jobs"][job_id] = {}
        metadata["jobs"][job_id]["root_identity"] = materialize(workspace.workspace(job_id))
    _write_json(root / "baseline.json", metadata)
    return workspace


def prepare_dispatch_workspace(project_root: Path, run_id: str, job_ids: list[str] | None, *,
                               artifact_root: Path | None = None, limits: SnapshotLimits = SnapshotLimits(),
                               baseline_from: str | None = None,
                               candidate_source: dict | None = None,
                               worker_setup: dict | None = None,
                               allow_directory_snapshot: bool = False) -> DispatchWorkspace:
    """Prepare or reopen one fixed task baseline; caller holds the task lock."""
    project_root = _absolute_root(project_root)
    _identifier(run_id)
    for job_id in job_ids or []:
        _identifier(job_id)
    if job_ids is not None and (len(set(job_ids)) != len(job_ids) or not job_ids):
        raise DispatchWorkspaceError("Dispatch needs unique nonempty job identities.")
    root = _artifact_root(project_root, run_id, artifact_root)
    if job_ids is not None:
        root.mkdir(parents=True, exist_ok=True)
    manifest = root / "baseline.json"
    if manifest.exists():
        metadata = json.loads(read_bytes(manifest, maximum=32 * 1024 * 1024))
        if (metadata.get("schema") not in {"dispatch_workspace.v1", "dispatch_workspace.v2", DIRECTORY_SNAPSHOT_SCHEMA}
                or metadata.get("run_id") != run_id
                or metadata.get("project_root") != str(project_root)
                or baseline_from is not None and metadata.get("baseline_from") != baseline_from
                or candidate_source is not None and metadata.get("candidate_source") != candidate_source
                or job_ids is not None and metadata.get("worker_setup") != worker_setup
                or (job_ids is not None and set(metadata.get("jobs", {})) != set(job_ids))):
            raise DispatchWorkspaceError("Dispatch replay does not match the retained task identity.")
        with AnchoredRepository(project_root, expected_identity=metadata["source_root_identity"]):
            pass
        directory_snapshot = metadata["schema"] == DIRECTORY_SNAPSHOT_SCHEMA
        if directory_snapshot and job_ids is not None and not allow_directory_snapshot:
            raise DispatchWorkspaceError("Directory snapshots can only run the original read-only tasks.")
        workspace_type = DirectoryDispatchWorkspace if directory_snapshot else DispatchWorkspace
        workspace = workspace_type(root, metadata, limits)
        workspace._baseline_capture()
        for job_id in metadata["jobs"]:
            workspace._verify_job(job_id)
        return workspace
    if job_ids is None:
        raise DispatchWorkspaceError("No retained dispatch baseline exists for this run.")
    if (root / "baseline").exists() or (root / "jobs").exists():
        raise DispatchWorkspaceError(f"Incomplete dispatch preparation retained at {root}; use a new run identity.")
    if baseline_from is not None and candidate_source is not None:
        raise DispatchWorkspaceError("A retry cannot replace its original source with a candidate.")
    identity = _expected_root_identity(project_root, None)
    baseline = root / "baseline"
    root_guard = None
    if baseline_from is not None:
        _identifier(baseline_from)
        if baseline_from == run_id:
            raise DispatchWorkspaceError("A retry cannot replace its original baseline.")
        original = prepare_dispatch_workspace(project_root, baseline_from, None, limits=limits)
        if original.metadata.get("worker_setup") != worker_setup:
            raise DispatchWorkspaceError("A retry keeps its original project setup command.")
        second = original._baseline_capture()
        if isinstance(original, DirectoryDispatchWorkspace):
            if not allow_directory_snapshot:
                raise DispatchWorkspaceError("A directory snapshot retry requires the original read-only policy.")
            return _prepare_directory_workspace(root, project_root, identity, run_id, job_ids, limits, second,
                git_state=original.metadata["source_git_state"], baseline_from=baseline_from)
        second.update(original_head=original.metadata["original_head"],
                      original_index=read_bytes(original.artifact_root / "original.index", maximum=32 * 1024 * 1024))
        _worktree(original.artifact_root / "baseline", baseline, original.metadata["baseline_commit"], repository=project_root)
        baseline_commit = original.metadata["baseline_commit"]
        root_guard = original.metadata.get("root_guard")
    elif candidate_source is not None:
        from goodteam_os.execution.candidate_probe import probe_candidate

        source = candidate_source["source"]
        integration = source["integration"]
        selected = candidate_source["selected"]
        prior = prepare_dispatch_workspace(project_root, candidate_source["dispatch_run_id"], None, limits=limits)
        candidate = Path(integration["candidate_path"]).absolute()
        head = integration["candidate_commit"]
        if (selected["project_root"] != str(project_root) or selected["candidate_commit"] != head
                or candidate.resolve() != candidate or candidate.name != "candidate"
                or candidate.parent.parent != prior.artifact_root
                or json.loads(read_bytes(candidate.parent / "integration.json")) != integration
                or _git_identity(candidate) != source["git_identity"]):
            raise DispatchWorkspaceError("The continuation candidate identity changed.")
        root_guard = prior.metadata.get("root_guard") or {
            "head": prior.metadata["original_head"], "files": prior.metadata["files"],
            "index_sha256": prior.metadata["original_index_sha256"]}
        def check_project_source():
            capture = _capture(project_root, limits, expected_identity=identity, original=True)
            observed = {"head": capture["original_head"], "files": _file_manifest(capture),
                        "index_sha256": hashlib.sha256(capture["original_index"]).hexdigest()}
            if observed != root_guard:
                raise DispatchWorkspaceError("The project source changed after the candidate was captured.")

        check_project_source()
        probe_candidate(candidate, head)
        candidate_identity = _expected_root_identity(candidate, None)
        first = _capture(candidate, limits, expected_identity=candidate_identity, original=True)
        _worktree(candidate, baseline, head, repository=project_root)
        second = _capture(candidate, limits, expected_identity=candidate_identity, original=True)
        if (_capture_identity(first) != _capture_identity(second)
                or _git_identity(candidate) != source["git_identity"]):
            raise DispatchWorkspaceError("The candidate changed during isolated dispatch preparation.")
        probe_candidate(candidate, head)
        check_project_source()
        baseline_commit = _raw_commit(baseline, second, second["original_head"], root)
    else:
        if allow_directory_snapshot:
            state = inspect_repository_git(project_root, expected_identity=identity)["state"]
            if state in {"non_git", "unborn"}:
                first = _capture_directory(project_root, limits, identity, source=True)
                second = _capture_directory(project_root, limits, identity, source=True)
                if _directory_snapshot_id(first) != _directory_snapshot_id(second):
                    raise DispatchWorkspaceError("Source changed during directory snapshot preparation.")
                return _prepare_directory_workspace(root, project_root, identity, run_id, job_ids, limits, second, git_state=state)
        first = _capture(project_root, limits, expected_identity=identity, original=True)
        _worktree(project_root, baseline, first["original_head"], repository=project_root)
        second = _capture(project_root, limits, expected_identity=identity, original=True)
        if _capture_identity(first) != _capture_identity(second):
            raise DispatchWorkspaceError(f"Source changed during dispatch preparation; incomplete artifacts retained at {root}.")
        baseline_commit = _raw_commit(baseline, second, second["original_head"], root)
    _overlay(baseline, second)
    _git(baseline, ["update-ref", "HEAD", baseline_commit])
    _git(baseline, ["read-tree", baseline_commit])
    (root / "original.index").write_bytes(second["original_index"])
    metadata = {"schema": "dispatch_workspace.v2", "run_id": run_id, "project_root": str(project_root),
                "source_root_identity": identity, "original_head": second["original_head"],
                "original_index_sha256": hashlib.sha256(second["original_index"]).hexdigest(),
                "baseline_commit": baseline_commit, "files": _file_manifest(second), "jobs": {},
                "baseline_root_identity": _expected_root_identity(baseline, None),
                "baseline_git_identity": _git_identity(baseline),
                **({"baseline_from": baseline_from} if baseline_from is not None else {}),
                **({"candidate_source": candidate_source} if candidate_source is not None else {}),
                **({"root_guard": root_guard} if root_guard is not None else {}),
                **({"worker_setup": worker_setup} if worker_setup else {}),
                "exclusion_policy": ["Git ignored untracked files", "untracked .pnpm-store cache",
                                     ".goodteam metadata", "empty directories"]}
    (root / "jobs").mkdir()
    workspace = DispatchWorkspace(root, metadata, limits)
    for job_id in job_ids:
        metadata["jobs"][job_id] = {}
        job_root = workspace.workspace(job_id)
        _worktree(baseline, job_root, baseline_commit, repository=project_root)
        _git(job_root, ["update-ref", "refs/worktree/goodteam-baseline", baseline_commit])
        _git(job_root, ["update-ref", "HEAD", second["original_head"]])
        _overlay(job_root, second)
        shutil.copyfile(root / "original.index", _git_path(job_root, "index"))
        metadata["jobs"][job_id] = {"root_identity": _expected_root_identity(job_root, None),
                                     "git_identity": _git_identity(job_root)}
    _write_json(manifest, metadata)
    return workspace


def verify_dispatch_result(project_root: Path, result: dict) -> dict:
    """Read the retained receipt and compare bytes without creating Git objects."""
    workspace = prepare_dispatch_workspace(project_root, result["dispatch_run_id"], None)
    return _verify_dispatch_result(workspace, result)


def verify_dispatch_results(project_root: Path, results: Iterable[dict]) -> Iterator[dict]:
    """Verify results in order, reopening each source dispatch once for this pass."""
    workspaces: dict[str, DispatchWorkspace] = {}
    for result in results:
        run_id = _identifier(result["dispatch_run_id"])
        if run_id not in workspaces:
            workspaces[run_id] = prepare_dispatch_workspace(project_root, run_id, None)
        yield _verify_dispatch_result(workspaces[run_id], result)


def _verify_dispatch_result(workspace: DispatchWorkspace, result: dict) -> dict:
    if isinstance(workspace, DirectoryDispatchWorkspace):
        return workspace.verify_result(result)
    job_id = _identifier(result["job_id"])
    root = workspace._verify_job(job_id)
    raw = read_bytes(workspace.artifact_root / f"result-{hashlib.sha256(job_id.encode()).hexdigest()[:24]}.json",
                     maximum=32 * 1024 * 1024)
    retained = json.loads(raw) if raw is not None else {}
    if (retained.get("job_id") != job_id or retained.get("workspace_path") != str(root)
            or retained.get("baseline_commit") != workspace.metadata["baseline_commit"]
            or retained.get("result_commit") != result.get("result_commit")):
        raise DispatchWorkspaceError("Retained Worker receipt differs from its published result.")
    first = _capture(root, workspace.limits, extra_paths=workspace.metadata["files"])
    second = _capture(root, workspace.limits, extra_paths=workspace.metadata["files"])
    if _capture_identity(first) != _capture_identity(second) or _file_manifest(second) != retained.get("files"):
        raise DispatchWorkspaceError("Retained Worker result changed after publication.")
    result_ref = "refs/goodteam/dispatch-result" if workspace.metadata["schema"] == "dispatch_workspace.v1" else "refs/worktree/goodteam-result"
    if (_read_git(root, ["rev-parse", result_ref + "^{commit}"]).strip().decode("ascii")
            != retained["result_commit"]):
        raise DispatchWorkspaceError("Retained Worker result commit changed after publication.")
    return {key: retained[key] for key in ("job_id", "workspace_path", "baseline_commit", "result_commit", "changed_files")}


def _search_job_has_launch_evidence(root: Path, *records: dict) -> bool:
    for record in records:
        invocation = record.get("invocation_evidence")
        if (record.get("started_at") or record.get("pid") is not None or record.get("process_alive") is True
                or invocation is not None and (
                    not isinstance(invocation, dict) or invocation.get("external_invocation") is True)):
            return True
    for name in ("stdout.txt", "stderr.txt", "pi_session.json", "pi_events.jsonl", "pi_protocol.jsonl",
                 "setup-result.json", "web_search.json", "dispatch-verify.json"):
        path = root / name
        if path.exists() or path.is_symlink():
            return True
    return bool(read_bytes(root / "result.md"))


def retire_unstarted_search_job(project_root: Path, job_id: str) -> dict:
    """Preserve the original untouched Worker request and record a refusal to start."""
    from goodteam_os.memory_storage import atomic_write

    root = Path(project_root) / ".goodteam" / "workers" / "jobs" / _identifier(job_id)
    with role_lock(root, create=False) as present:
        raw = read_bytes(root / "job.json", maximum=1024 * 1024) if present else None
        job = json.loads(raw) if raw is not None else {}
        if (job.get("id") != job_id or job.get("adapter") not in {"pi", "pi-rpc"}
                or job.get("web_search") is None):
            raise DispatchWorkspaceError("Missing original Pi Web Search request.")
        identity = {key: job[key] for key in ("run_id", "role", "adapter", "project_key", "project_task_id",
                                             "track_id", "idempotency_key", "method_loading_mode",
                                             "task_skill_context", "skill_execution_snapshot_ref") if key in job}
        path = root / "status.json"
        if read_bytes(path, maximum=1024 * 1024) is not None:
            old, _proof = dispatch_job_terminal(project_root, {
                **identity, "job_id": job_id, "dispatch_run_id": job["run_id"],
            })
            return old
        if job.get("status") != "queued" or _search_job_has_launch_evidence(root, job):
            raise DispatchWorkspaceError("The original Pi Worker may have started. Preserve its execution evidence.")
        status = {**identity, "job_id": job_id, "status": "failed", "failure_class": WEB_SEARCH_RETIRED,
                  "summary": "Web Search has been retired. This Worker was refused before launch.",
                  "updated_at": datetime.now(UTC).isoformat(), "process_alive": False,
                  "original_job_sha256": hashlib.sha256(raw).hexdigest(),
                  "invocation_evidence": {"kind": "unavailable", "adapter": job["adapter"], "provider": "none",
                                          "external_invocation": False, "reason": WEB_SEARCH_RETIRED}}
        atomic_write(path, json.dumps(status, sort_keys=True).encode("utf-8"))
        return status


def dispatch_job_terminal(project_root: Path, result: dict, *, check_report_binding: bool = True) -> tuple[dict, str]:
    """Read an original host return, pre-launch refusal, or explicit local retirement."""
    job_id = _identifier(result["job_id"])
    source_id = _identifier(result["dispatch_run_id"])
    root = Path(project_root) / ".goodteam" / "workers" / "jobs" / job_id
    raw = read_bytes(root / "status.json", maximum=1024 * 1024)
    job_raw = read_bytes(root / "job.json", maximum=1024 * 1024)
    if raw is None or job_raw is None:
        raise DispatchWorkspaceError("Original Worker termination is unknown; preserve its attempt.")
    status, job = json.loads(raw), json.loads(job_raw)
    immutable_request = False
    if (isinstance(job, dict) and isinstance(status, dict) and job.get("status") == "queued"
            and job.get("method_loading_mode") and status.get("method_loading_mode") == job["method_loading_mode"]
            and status.get("task_skill_context") == job.get("task_skill_context")):
        # Ordinary Role method jobs keep job.json immutable. Validate that request against
        # its existing captured input, rather than treating its queued label as
        # a still-running process. The exit checks below remain unchanged.
        from goodteam_os.skills.pi_methods import RoleMethodInput
        from goodteam_os.workers import WorkerJobStore

        RoleMethodInput(WorkerJobStore(project_root), job_id, prepare=False)
        immutable_request = True
    refused = isinstance(status, dict) and status.get("failure_class") == WEB_SEARCH_RETIRED
    if (not isinstance(status, dict) or not isinstance(job, dict)
            or job.get("id") != job_id or job.get("run_id") != source_id
            or status.get("job_id") != job_id or status.get("run_id") != source_id
            or any(status.get(key) != job.get(key) or job.get(key) != result.get(key) for key in ("role", "adapter"))
            or (not immutable_request and not refused and job.get("status") != status.get("status"))
            or status.get("process_alive") is True):
        raise DispatchWorkspaceError("Original Worker termination is unknown or still live.")
    proof = hashlib.sha256(raw + b"\0" + job_raw).hexdigest()
    if refused:
        invocation = status.get("invocation_evidence")
        fields = ("project_key", "project_task_id", "track_id", "idempotency_key",
                  "method_loading_mode", "task_skill_context", "skill_execution_snapshot_ref")
        if (job.get("adapter") not in {"pi", "pi-rpc"} or job.get("web_search") is None
                or (job.get("method_loading_mode") and not immutable_request)
                or job.get("status") != "queued" or status.get("status") != "failed"
                or status.get("process_alive") is not False or status.get("pid") is not None
                or status.get("exit_code") is not None
                or status.get("original_job_sha256") != hashlib.sha256(job_raw).hexdigest()
                or any(status.get(key) != job.get(key) for key in fields)
                or check_report_binding and any(job.get(key) != result.get(key) for key in ("project_task_id", "track_id"))
                or not isinstance(invocation, dict) or invocation.get("external_invocation") is not False
                or invocation.get("reason") != WEB_SEARCH_RETIRED
                or _search_job_has_launch_evidence(root, job, status)):
            raise DispatchWorkspaceError("The retired Web Search refusal does not match an unstarted original Worker.")
        return status, proof
    retired = (read_bytes(dispatch_artifact_root(project_root, source_id) / ("retired-worker-" + job_id + ".json"))
               if status.get("status") == "running" else None)
    if retired is not None:
        import socket

        receipt = json.loads(retired)
        expected = {"project_root": str(Path(project_root).resolve()), "dispatch_run_id": source_id,
                    "job_id": job_id, "source_digest": proof, "pid": status.get("pid"),
                    "host": socket.gethostname(), "producer": "local_operator", "processes_stopped": True}
        if (not isinstance(receipt, dict) or any(receipt.get(key) != value for key, value in expected.items())
                or status.get("status") != "running" or status.get("exit_code") is not None):
            raise DispatchWorkspaceError("The explicit Worker retirement does not match its original evidence.")
        return {**status, "raw_status": "running", "status": "failed", "process_alive": False,
                "termination_source": "operator_confirmed_retirement", "exit_code": None,
                "summary": "Operator confirmed the interrupted Worker and its related processes stopped; exit code unknown."}, hashlib.sha256(raw + b"\0" + job_raw + b"\0" + retired).hexdigest()
    if status.get("status") == "aborted" and job["adapter"] == "codex":
        from goodteam_os.native_worker_events import native_worker_capabilities

        invocation = status.get("invocation_evidence")
        binding = ("project_key", "project_task_id", "track_id")
        command = job.get("idempotency_key")
        # Older native stop receipts have only the command key. Confirmed
        # batch recovery independently binds the raw job to its original track.
        same_binding = (not any(key in status for key in binding)
                        or all(key in status and status[key] == job.get(key) for key in binding))
        if (isinstance(command, str) and command and status.get("idempotency_key") == command
                and same_binding and status.get("termination_confirmed") is True and status.get("pid") is None
                and status.get("disposition") == "stopped"
                and isinstance(invocation, dict) and invocation.get("external_invocation") is True
                and type(status.get("exit_code")) is int
                and not native_worker_capabilities(root)["process_owned"]):
            return status, proof
    if status.get("status") not in {"completed", "failed"}:
        raise DispatchWorkspaceError("Original Worker termination is unknown or still live.")
    exit_code = status.get("exit_code")
    if job["adapter"] not in {"fake", "noop"} and (
            type(exit_code) is not int or (exit_code == 0) != (status["status"] == "completed")):
        raise DispatchWorkspaceError("Original Worker has no observed process exit; timeout is not proof of termination.")
    return status, proof


def read_dispatch_recovery(project_root: Path, source: dict) -> dict:
    """Reopen the exact failed receipt selected by an explicit recovery action."""
    raw = read_bytes(dispatch_artifact_root(project_root, source["run_id"]) / "report.json")
    if raw is None or hashlib.sha256(raw).hexdigest() != source["report_digest"]:
        raise DispatchWorkspaceError("The original dispatch recovery receipt changed.")
    report = json.loads(raw)
    if report.get("run_id") != source["run_id"] or report.get("project_root") != str(Path(project_root).resolve()):
        raise DispatchWorkspaceError("The recovery receipt belongs to another project.")
    selected = set(source["retry_task_ids"])
    if not selected or not selected.issubset({job.get("project_task_id") for job in report["jobs"]}):
        raise DispatchWorkspaceError("Recovery tasks do not belong to the original report.")
    for job in report["jobs"]:
        job.setdefault("dispatch_run_id", report["run_id"])
        status, _proof = dispatch_job_terminal(project_root, job)
        if job["project_task_id"] in selected:
            if (status["status"] != "failed" or status.get("failure_class") == WEB_SEARCH_RETIRED
                    or job.get("outcome") == "ok"):
                raise DispatchWorkspaceError("Only an observed failed Worker can receive a new attempt.")
        elif job.get("outcome") == "ok":
            verify_dispatch_result(project_root, job)
    return report

