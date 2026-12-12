"""Seed the on-disk format produced by the retired Issue execution loop."""

from hashlib import sha256
import json
from pathlib import Path

from goodteam_os.execution.models import ExecutionRun, ExecutionTask, GitHubBinding, LedgerEvent


_REPO = "LukeJiaoR/GoodTeam"
_EXECUTION = "exec_legacy"
_TASK = "task_legacy"
_TIME = "2026-07-06T03:00:00Z"


def seed_ledger(root: Path) -> tuple[str, tuple[Path, ...]]:
    record = root / ".goodteam" / "executions" / _EXECUTION
    record.mkdir(parents=True)
    task = ExecutionTask(_TASK, "github_issue", _REPO, 216, "Historical Issue", "", "Review stored records",
                         "completed", _TIME, _TIME)
    run = ExecutionRun(_EXECUTION, _TASK, "worker_legacy", "fake", "succeeded", "goodteam/archive", 2160, _TIME, _TIME)
    events = [
        ("pr_opened", "github", {"transition": "pr_opened", "repo": _REPO, "pr_number": 2160}),
        ("status_changed", "github", {"transition": "ci_observed", "state": "success", "summary": {"state": "success"}}),
        ("review_recorded", "github", {"transition": "review_recorded", "review_state": "APPROVED"}),
        ("review_recorded", "system", {"transition": "review_decision_recorded", "decision": "approve",
                                      "reviewer": "maintainer", "reason": "Reviewed the archived patch"}),
        ("completed", "github", {"transition": "merge_completed", "repo": _REPO, "pr_number": 2160,
                                  "merge_commit_sha": "archive-head", "merged_at": _TIME}),
    ]
    payloads = {
        "task.json": task.to_json(),
        "run.json": run.to_json(),
        "events.jsonl": "".join(
            LedgerEvent(f"{_EXECUTION}:{index:04d}", _EXECUTION, _TASK, event, actor, fields, _TIME).to_json() + "\n"
            for index, (event, actor, fields) in enumerate(events, 1)
        ),
    }
    paths = tuple(record / name for name in payloads)
    for path, data in zip(paths, payloads.values(), strict=True):
        path.write_text(data, encoding="utf-8")
    return _EXECUTION, paths


def seed_review(root: Path) -> tuple[str, Path, Path]:
    execution, paths = seed_ledger(root)
    record = paths[0].parent
    binding = GitHubBinding(_REPO, 216, 2160, "goodteam/archive", execution)
    (record / "bindings.json").write_text(binding.to_json(), encoding="utf-8")
    artifacts = record / "artifacts"
    artifacts.mkdir()
    patch = artifacts / "pr-diff.patch"
    content = ("diff --git a/work.py b/work.py\n--- a/work.py\n+++ b/work.py\n"
               "@@ -1 +1 @@\n-return False\n+return True\n")
    patch.write_text(content, encoding="utf-8")
    metadata = artifacts / "pr-diff.json"
    metadata.write_text(json.dumps({
        "schema_version": "execution_pr_diff.v1",
        "patch_path": str(patch.relative_to(root)),
        "patch_sha256": sha256(content.encode()).hexdigest(),
        "changed_files": [{"path": "work.py", "status": "modified", "additions": 1, "deletions": 1}],
    }), encoding="utf-8")
    return execution, metadata, patch
