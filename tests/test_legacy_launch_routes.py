import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import pytest

from goodteam_os import web
from goodteam_os.project_import import confirm_project_mode, import_project
from tests.review_workbench_helpers import seed_review


@pytest.fixture
def serve_dashboard(monkeypatch):
    server_type = web.ThreadingHTTPServer

    def verify(workspace, check):
        class TestServer(server_type):
            def serve_forever(self):
                thread = threading.Thread(target=super().serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                try:
                    check(*self.server_address)
                finally:
                    self.shutdown()
                    thread.join()

        monkeypatch.setattr(web, "ThreadingHTTPServer", TestServer)
        web.serve(workspace, port=0)

    return verify


def test_retired_write_routes_are_not_served(tmp_path, serve_dashboard):
    execution_id, _, _ = seed_review(tmp_path)

    def check(host, port):
        origin = f"http://{host}:{port}"
        for prefix in ("", "/api"):
            for route, body in (
                ("/dispatch-track", "{}"),
                ("/smoke-run", '{"suite":"not-a-suite"}'),
                ("/server-actions/run", "{}"),
                ("/personal-skill", "{}"),
                ("/project-config", "{}"),
                ("/project-delete", "{}"),
                ("/report-bug", "{}"),
                ("/context-estimate", "{}"),
                ("/context-generate", "{}"),
                ("/open-path", "{}"),
                ("/executions/retired/run", "{}"),
                (f"/executions/{execution_id}/pr", "{}"),
                (f"/executions/{execution_id}/ci", "{}"),
                (f"/executions/{execution_id}/review-workbench/decision", "{}"),
                (f"/executions/{execution_id}/correction/start", "{}"),
                (f"/executions/{execution_id}/correction/stop", "{}"),
                (f"/executions/{execution_id}/correction/prepare-worker", "{}"),
            ):
                connection = HTTPConnection(host, port, timeout=5)
                try:
                    path = prefix + route
                    connection.request("POST", path, body, {"Origin": origin, "Content-Type": "application/json"})
                    assert connection.getresponse().status == 404, path
                finally:
                    connection.close()
        query = urlencode({"project_root": str(tmp_path)})
        for route, status in (
            ("/api/server-actions/audit", 200),
            (f"/api/executions/{execution_id}/review-workbench?{query}", 200),
            (f"/review-workbench/{execution_id}?{query}", 404),
            ("/api/devloop", 404),
            ("/api/personal-skill", 404),
            ("/api/personal-skill/current", 404),
            ("/api/memory/cross?role=orchestrator&query=legacy&scope=DEMO", 404),
            ("/api/providers/usage", 404),
        ):
            connection = HTTPConnection(host, port, timeout=5)
            try:
                connection.request("GET", route)
                assert connection.getresponse().status == status, route
            finally:
                connection.close()

    serve_dashboard(tmp_path, check)


def test_work_state_header_uses_project_config_without_directory_scan(tmp_path, monkeypatch, serve_dashboard):
    workspace = tmp_path / "workspace"
    ready_root = tmp_path / "ready"
    pending_root = tmp_path / "pending"
    legacy_root = tmp_path / "legacy"
    for root in (ready_root, pending_root, legacy_root):
        root.mkdir()
    import_project(workspace, str(ready_root), "Ready Project", "READY", default_worker_mode="fake")
    confirm_project_mode(workspace, "READY", ready_root, "new_project")
    ready = web.ProjectReadinessExecutor(workspace).start(
        "READY", ready_root, {"goal": "Build", "brief": "Local project"}, background=False,
    )
    assert ready["lifecycle"] == "ready"
    pending = import_project(workspace, str(pending_root), "Pending Project", "PENDING", default_worker_mode="noop")
    assert pending["readiness"]["lifecycle"] != "ready"
    (workspace / "projects" / "legacy.local.yaml").write_text(
        f"key: LEGACY\nrepos:\n  app: {legacy_root}\ndelivery_mode: old_workflow\n", encoding="utf-8",
    )

    unrelated = ready_root / "unrelated-directory"
    unrelated.mkdir()
    disallowed_scans = {unrelated, Path.home()}
    original_iterdir = Path.iterdir

    def guarded_iterdir(path):
        assert path not in disallowed_scans, path
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", guarded_iterdir)
    audit_reads = []
    read_events = web.TeamControlPlaneStore.read_events

    def observe_team_audit_read(store, **kwargs):
        audit_reads.append(kwargs)
        return read_events(store, **kwargs)

    monkeypatch.setattr(web.TeamControlPlaneStore, "read_events", observe_team_audit_read)

    def check(host, port):
        for key, name, mode in (
            ("READY", "Ready Project", "fake"),
            ("PENDING", "Pending Project", "noop"),
            ("LEGACY", "GoodTeam", "codex"),
        ):
            connection = HTTPConnection(host, port, timeout=5)
            try:
                connection.request("GET", f"/api/state?project={key}")
                response = connection.getresponse()
                payload = json.loads(response.read())
                assert response.status == 200, payload
                assert payload["task_assistant_session"]["project_key"] == key
                assert payload["project_assistant"]["project_key"] == key
                assert set(payload["team_workspace"]) == {"schema_version", "mission", "execution_actors", "attention_request"}
                assert "worker_jobs" not in payload
                assert payload["start_context"] == {
                    "project_name": name,
                    "worker_backend": {"mode": mode},
                    "worker_backend_options": web.WORKER_BACKEND_OPTIONS,
                }
            finally:
                connection.close()

        assert audit_reads == []
        connection = HTTPConnection(host, port, timeout=5)
        try:
            connection.request("GET", "/api/projects/READY/team")
            response = connection.getresponse()
            assert response.status == 200
            assert isinstance(json.loads(response.read())["events"], list)
            assert audit_reads == [{"limit": 200}]
        finally:
            connection.close()

    serve_dashboard(workspace, check)
