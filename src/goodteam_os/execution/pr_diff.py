from __future__ import annotations

import json
from hashlib import sha256
from collections.abc import Callable
from pathlib import Path
from typing import Any

from goodteam_os._local_json import read_json_object
from goodteam_os.skills.filesystem import directory, replace_file
from goodteam_os.execution.github import GitHubExecutionBindingStore
from goodteam_os.execution.ledger import ExecutionLedger
from goodteam_os.execution.models import (
    ExecutionActor,
    ExecutionRunStatus, LedgerEventType,
)
from goodteam_os.execution.pr_diff_contract import (
    DIFF_ARTIFACT_SCHEMA_VERSION, DIFF_ARTIFACT_TRANSITION,
    artifact_json_path, artifact_patch_path, relative_artifact_path,
)
from goodteam_os.execution.review_workbench_contract import utc_now


Clock = Callable[[], str]


class PullRequestDiffArtifactService:
    def __init__(
        self,
        project_root: Path,
        github_client: object | None,
        *,
        base_ref: str = "main",
        clock: Clock | None = None,
    ):
        self.project_root = Path(project_root)
        self.github_client = github_client
        self.base_ref = base_ref
        self._clock = clock or utc_now
        self.ledger = ExecutionLedger(self.project_root)
        self.binding_store = GitHubExecutionBindingStore(self.project_root)

    def persist(self, execution_id: str) -> dict[str, Any]:
        run = self.ledger.read_run(execution_id)
        if run is None:
            return _unavailable("execution_run_missing")
        if run.status is not ExecutionRunStatus.SUCCEEDED:
            return _unavailable("execution_not_completed")

        binding = self.binding_store.read_binding(execution_id)
        if binding is None or binding.pr_number is None:
            return _unavailable("pr_binding_missing")

        source = self._fetch_source(binding.repo, binding.pr_number)
        changed_files = _changed_files(source)
        if not changed_files:
            return _unavailable("diff_source_unavailable")

        artifact_path = artifact_json_path(self.project_root, execution_id)
        patch_path = artifact_patch_path(self.project_root, execution_id)
        text = _string(source.get("patch") or source.get("patch_content"))
        patch = (text + "\n").encode("utf-8") if text else b""
        with self.ledger.event_lock(execution_id):
            try:
                existing = read_json_object(artifact_path)
            except (ValueError, OSError):
                return _unavailable("diff_artifact_unreadable", artifact_path=str(artifact_path))
            metadata = {
                "schema_version": DIFF_ARTIFACT_SCHEMA_VERSION, "execution_id": execution_id,
                "repo": binding.repo, "pr_number": binding.pr_number, "branch_name": binding.branch_name or run.branch_name,
                "base_ref": _string(source.get("base_ref")) or self.base_ref,
                "head_sha": _string(source.get("head_sha")) or _head_sha(self.ledger, execution_id),
                "changed_files": changed_files,
                "patch_path": relative_artifact_path(execution_id, "pr-diff.patch") if patch else "",
            }
            if patch and (existing is None or "patch_sha256" in existing):
                metadata["patch_sha256"] = sha256(patch).hexdigest()
            if existing is None and artifact_path.exists():
                return _unavailable("diff_artifact_changed", artifact_path=str(artifact_path))
            if existing is not None:
                saved_metadata = {key: value for key, value in existing.items() if key != "created_at"}
                if saved_metadata != metadata:
                    return _unavailable("diff_artifact_changed", changed_files=changed_files, artifact_path=str(artifact_path))
            write_patch = bool(patch)
            if existing is not None and patch:
                if patch_path.is_file():
                    if patch_path.read_bytes() != patch:
                        return _unavailable("diff_artifact_changed", changed_files=changed_files, artifact_path=str(artifact_path))
                    write_patch = False
                elif "patch_sha256" not in existing:
                    return _unavailable("diff_patch_unavailable", changed_files=changed_files, artifact_path=str(artifact_path))

            # Publish the patch before its referencing metadata. Only a
            # matching saved digest can recover a missing published patch.
            if existing is None or write_patch:
                parent = artifact_json_path(self.project_root.resolve(), execution_id).parent
                with directory(parent, create=True) as fd:
                    if write_patch:
                        replace_file(fd, patch_path.name, patch)
                    if existing is None:
                        payload = {**metadata, "created_at": self._clock()}
                        replace_file(fd, artifact_path.name, (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode())
            location = str(patch_path) if patch else ""
            event, _ = self.ledger.record_event(
                execution_id, run.task_id, event_type=LedgerEventType.STATUS_CHANGED, actor=ExecutionActor.SYSTEM,
                payload={
                    "transition": DIFF_ARTIFACT_TRANSITION, "execution_id": execution_id,
                    "artifact_path": str(artifact_path), "patch_path": location,
                    "changed_file_count": len(changed_files), "source": "review_workbench",
                    "schema_version": DIFF_ARTIFACT_SCHEMA_VERSION,
                },
                created_at=self._clock(), match_fields=("transition", "artifact_path"),
            )
            return {"status": "persisted" if existing is None else "deduped", "artifact_path": str(artifact_path),
                    "patch_path": location, "changed_files": changed_files, "event": event.to_dict()}

    def _fetch_source(self, repo: str, pr_number: int) -> dict[str, Any] | None:
        if self.github_client is None:
            return None
        fetch = getattr(self.github_client, "fetch_pr_diff", None)
        if not callable(fetch):
            return None
        payload = fetch(repo, pr_number)
        return dict(payload) if isinstance(payload, dict) else None


def _changed_files(source: dict[str, Any] | None) -> list[dict[str, Any]]:
    if source is None:
        return []
    files = source.get("changed_files")
    if not isinstance(files, list):
        return []
    return [_changed_file(file) for file in files if isinstance(file, dict)]


def _changed_file(file: dict[str, Any]) -> dict[str, Any]:
    return {
        "path": _string(file.get("path")),
        "status": _string(file.get("status")),
        "additions": _int(file.get("additions")),
        "deletions": _int(file.get("deletions")),
        "patch_excerpt": _string(file.get("patch_excerpt"))[:2000],
    }


def _head_sha(ledger: ExecutionLedger, execution_id: str) -> str:
    for event in reversed(ledger.read_events(execution_id)):
        for key in ("head_sha", "commit_sha", "merge_commit_sha"):
            value = _string(event.payload.get(key))
            if value:
                return value
    return ""


def _unavailable(reason: str, **extra: Any) -> dict[str, Any]:
    return {"status": "unavailable", "reason": reason, "changed_files": [], **extra}


def _string(value: object) -> str:
    return "" if value is None else str(value).strip()


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
