"""[INPUT]: 临时执行账本与 GitHub 夹具。
[OUTPUT]: 验证 CLI、HTTP 和记忆归档使用的执行证据。
[POS]: 通过执行证据入口验证账本回放与只读查询。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from __future__ import annotations

import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

import pytest

from goodteam_os import cli, web
from goodteam_os.execution import pr_diff
from goodteam_os.execution.evidence import ExecutionEvidenceService
from goodteam_os.execution.ledger import ExecutionLedger
from tests.review_workbench_helpers import (
    full_lifecycle as _full_lifecycle,
    memory_event_files as _memory_event_files,
)


class FakeRequest:
    def makefile(self, *args, **kwargs):
        return BytesIO()


def test_diff_publication_recovers_matching_patch_and_rejects_changed_bytes(tmp_path, monkeypatch):
    api, execution_id = _full_lifecycle(tmp_path)
    metadata = pr_diff.artifact_json_path(tmp_path, execution_id)
    patch = pr_diff.artifact_patch_path(tmp_path, execution_id)
    publish = pr_diff.replace_file

    def interrupt(fd, name, data):
        if name == metadata.name:
            raise OSError("interrupted publication")
        publish(fd, name, data)

    with monkeypatch.context() as attempt:
        attempt.setattr(pr_diff, "replace_file", interrupt)
        with pytest.raises((ValueError, OSError)):
            api.persist_pr_diff(execution_id)
    assert patch.is_file() and not metadata.exists()
    first = api.persist_pr_diff(execution_id)
    retained = patch.read_bytes()
    patch.unlink()
    replay = api.persist_pr_diff(execution_id)
    assert (first["status"], replay["status"]) == ("persisted", "deduped")
    assert first["event"] == replay["event"] and patch.read_bytes() == retained

    patch.write_bytes(retained.replace(b"return True", b"return None"))
    review = api.get_review_workbench(execution_id)
    assert review["diff"]["patch_state"] == "digest_mismatch"
    assert "patch_digest_mismatch" in {warning["code"] for warning in review["warnings"]}
    assert api.persist_pr_diff(execution_id)["reason"] == "diff_artifact_changed"

    # Historical metadata still works with its original bytes. A missing
    # legacy patch has no saved hash against which to authenticate a repair.
    legacy = json.loads(metadata.read_text())
    del legacy["patch_sha256"]
    metadata.write_text(json.dumps(legacy))
    patch.write_bytes(retained)
    assert api.persist_pr_diff(execution_id)["status"] == "deduped"
    patch.unlink()
    assert api.persist_pr_diff(execution_id)["reason"] == "diff_patch_unavailable"


def test_cli_review_is_read_only_for_ledger_and_memory(tmp_path, capsys):
    api, execution_id = _full_lifecycle(tmp_path)
    api.persist_pr_diff(execution_id)
    ledger = ExecutionLedger(tmp_path)
    before_events = ledger.read_events(execution_id)
    before_memory = _memory_event_files(tmp_path)

    exit_code = cli.main(
        [
            "execution",
            "review",
            "--execution-id",
            execution_id,
            "--project-root",
            str(tmp_path),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["execution_id"] == execution_id

    provenance = ExecutionEvidenceService(tmp_path).build_provenance(execution_id)
    for field in ("ci_summary", "review_summary", "merge_summary", "final_status"):
        assert provenance[field] == payload["evidence"][field]
    assert provenance["final_status"] == "completed"
    assert provenance["pr"] == payload["evidence"]["pr"]["ref"] == "LukeJiaoR/GoodTeam#2160"
    assert payload["evidence"]["github_broker_status"]["pr"]["number"] == 2160
    assert provenance["ci_summary"]["state"] == "success"
    assert provenance["review_summary"] == {"reviews": 1, "comments": 1, "states": ["APPROVED"]}
    assert provenance["merge_summary"]["merged"] is True
    assert ledger.read_events(execution_id) == before_events
    assert _memory_event_files(tmp_path) == before_memory


def test_http_review_returns_json_but_not_the_standalone_page(tmp_path, monkeypatch):
    api, execution_id = _full_lifecycle(tmp_path)
    api.persist_pr_diff(execution_id)
    request = _capture_dashboard_requests(tmp_path, monkeypatch)
    root = quote(str(tmp_path))

    status, headers, body = request("GET", f"/api/executions/{execution_id}/review-workbench?project_root={root}")
    payload = json.loads(body)
    assert status == 200
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert payload["schema_version"] == "review_workbench.v1"
    assert payload["diff"]["summary"] == "2 files changed (+130/-2)"

    status, _, _ = request("GET", f"/review-workbench/{execution_id}?project_root={root}")
    assert status == 404


def _capture_dashboard_requests(workspace: Path, monkeypatch):
    captured_handler_class = None

    def mock_server(addr, handler_class):
        nonlocal captured_handler_class
        captured_handler_class = handler_class

        class FakeServer:
            server_port = 8788

            def serve_forever(self):
                pass

        return FakeServer()

    monkeypatch.setattr(web, "ThreadingHTTPServer", mock_server)
    web.serve(workspace, host="127.0.0.1", port=8788)
    assert captured_handler_class is not None

    def simulate(method: str, path: str):
        class SimulatedHandler(captured_handler_class):
            def __init__(self):
                self.request = FakeRequest()
                self.client_address = ("127.0.0.1", 12345)
                self.server = type("Server", (), {"server_port": 8788})()
                self.headers = {"Host": "127.0.0.1:8788"}
                self.path = path
                self.wfile = BytesIO()
                self.rfile = BytesIO()
                self.responses = []
                self.response_headers = {}

            def send_response(self, code, message=None):
                self.responses.append(code)

            def send_header(self, keyword, value):
                self.response_headers[keyword] = value

            def end_headers(self):
                pass

            def send_error(self, code, message=None, explain=None):
                self.responses.append(code)

        handler = SimulatedHandler()
        if method == "GET":
            handler.do_GET()
        else:
            handler.do_POST()
        return (
            handler.responses[-1],
            handler.response_headers,
            handler.wfile.getvalue().decode("utf-8"),
        )

    return simulate



def test_product_history_does_not_import_the_legacy_dispatcher():
    subprocess.run([sys.executable, "-c", """
import sys
from goodteam_os import cli, web
legacy = ("goodteam_os.execution.api", "goodteam_os.execution.orchestrator")
assert not any(module in sys.modules for module in legacy)
from goodteam_os.execution import ExecutionAPI, ExecutionOrchestrator
assert ExecutionAPI.__module__ == legacy[0]
assert ExecutionOrchestrator.__module__ == legacy[1]
"""], check=True)


def test_history_replays_worker_views_from_one_job_listing(tmp_path, monkeypatch):
    api, execution_id = _full_lifecycle(tmp_path)
    list_jobs = api.worker_store.list_jobs
    seen = []

    def snapshot():
        result = list_jobs()
        seen.append(result)
        return result

    monkeypatch.setattr(api.worker_store, "list_jobs", snapshot)
    replay = api.replay(execution_id)
    assert len(seen) == 1
    assert replay["worker_job"]["id"] == replay["run"]["worker_job_id"]
    assert replay["worker_jobs"] == [replay["worker_job"]]


def test_builder_keeps_original_worker_binding_without_loading_dispatcher():
    subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from goodteam_os.execution.candidate_builder import builder_source
from goodteam_os.execution.models import ExecutionRunStatus
from goodteam_os.execution.task_snapshot import TaskInputError

snapshot = SimpleNamespace(job_id="original", execution_id="execution", data=b"captured",
                           task=SimpleNamespace(task_id="task"), to_dict=lambda: {"adapter": "codex"})
run = SimpleNamespace(execution_id="execution", task_id="task", worker_job_id="replacement",
                      adapter="codex", status=ExecutionRunStatus.SUCCEEDED)
with patch("goodteam_os.workers.WorkerJobStore.admit_task_input", return_value=snapshot), \\
     patch("goodteam_os.execution.ledger.ExecutionLedger.read_run", return_value=run):
    try:
        builder_source(Path("."), snapshot, "original")
    except TaskInputError as exc:
        assert exc.code == "task_input_job_mismatch", exc
    else:
        raise AssertionError("Builder accepted a different Worker")
assert "goodteam_os.execution.orchestrator" not in sys.modules
"""], check=True)
