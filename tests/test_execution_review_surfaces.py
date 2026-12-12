"""Read archived Issue, PR and review records without recreating their writer."""

import json
import os
import subprocess
import sys

from goodteam_os import cli, web
from tests.review_workbench_helpers import seed_review


def test_retired_history_respects_the_original_patch_digest(tmp_path):
    execution_id, metadata, patch = seed_review(tmp_path)
    query = {"project_root": [str(tmp_path)]}
    path = f"/api/executions/{execution_id}/review-workbench"
    original = patch.read_text(encoding="utf-8")
    assert web.handle_execution_get(path, query)[1]["diff"]["patch_state"] == "available"

    patch.write_text(original.replace("return True", "return None"), encoding="utf-8")
    status, report = web.handle_execution_get(path, query)
    assert status == 200
    assert report["diff"]["patch_state"] == "digest_mismatch"
    assert "patch_digest_mismatch" in {warning["code"] for warning in report["warnings"]}

    legacy = json.loads(metadata.read_text(encoding="utf-8"))
    legacy.pop("patch_sha256")
    metadata.write_text(json.dumps(legacy), encoding="utf-8")
    patch.write_text(original, encoding="utf-8")
    assert web.handle_execution_get(path, query)[1]["diff"]["patch_state"] == "available"


def test_cli_and_http_replay_keep_archived_issue_pr_and_decision(tmp_path, capsys):
    execution_id, _, _ = seed_review(tmp_path)

    def saved_records():
        return {path: path.read_bytes() for path in (tmp_path / ".goodteam").rglob("*") if path.is_file()}

    before = saved_records()
    cli_records = {}
    for command in ("replay", "review"):
        result = cli.main(["execution", command, "--execution-id", execution_id, "--project-root", str(tmp_path)])
        payload = json.loads(capsys.readouterr().out)
        assert result == 0 and payload["execution_id"] == execution_id
        cli_records[command] = payload
        if command == "replay":
            assert payload["task"]["issue_number"] == 216
            assert payload["binding"]["pr_number"] == 2160
            assert payload["events"][-1]["payload"]["transition"] == "merge_completed"
        else:
            assert payload["schema_version"] == "review_workbench.v1"
            assert payload["status"] == "completed"
            assert payload["diff"]["summary"] == "1 files changed (+1/-1)"
            assert payload["reviewer_decision"]["reviewer"] == "maintainer"
            assert payload["evidence"]["ci_summary"] == {"state": "success"}
            assert payload["evidence"]["pr"]["ref"] == "LukeJiaoR/GoodTeam#2160"
    query = {"project_root": [str(tmp_path)]}
    for suffix, command in (("", "replay"), ("/ledger", "replay"), ("/review-workbench", "review")):
        status, history = web.handle_execution_get(f"/api/executions/{execution_id}{suffix}", query)
        assert status == 200
        assert history == cli_records[command]
    assert saved_records() == before


def test_core_imports_leave_legacy_history_modules_unloaded():
    completed = subprocess.run(
        [sys.executable, "-c", """
import sys
from goodteam_os import cli, web
from goodteam_os.execution import candidate_probe

history = {"api", "evidence_manifest", "ledger", "review_workbench", "github_broker_status"}
assert not {f"goodteam_os.execution.{name}" for name in history} & set(sys.modules)
"""],
        env=os.environ.copy(),
        capture_output=True, text=True, check=False, timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
