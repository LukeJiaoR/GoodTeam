"""Real Git, a private project registry and no model or Worker invocation."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import threading
import time

import pytest

from goodteam_os import project_clone, web
from goodteam_os.project_clone import clone_status, start_clone, verified_clone_root
from goodteam_os.project_import import ProjectImportError
from goodteam_os.task_assistant_session import TaskAssistantSessionStore


def _settled(workspace, request_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        receipt = clone_status(workspace, request_id)
        if receipt["status"] not in {"starting", "cloning", "verifying"}:
            return receipt
        time.sleep(0.02)
    pytest.fail("The clone did not settle")


def _seed(root):
    subprocess.run(["git", "init", "-qb", "stock", str(root)], check=True)
    (root / "brief.txt").write_text("Only record incoming stock.\n")
    subprocess.run(["git", "-C", str(root), "add", "brief.txt"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", "Initial inventory requirement"], check=True)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def test_clone_replay_and_import_resume_bind_the_real_checkout(tmp_path):
    workspace = tmp_path / "workspace"
    source, target = tmp_path / "source", tmp_path / "inventory"
    expected = _seed(source)
    args = workspace, "entry-1", str(source), str(target), "stock"
    first = start_clone(*args)
    assert start_clone(*args)["attempt_id"] == first["attempt_id"]
    result = _settled(workspace, "entry-1")
    assert (result["status"], result["revision"], result["branch"]) == ("cloned", expected, "stock")
    assert Path(result["root"]).joinpath("brief.txt").read_text() == "Only record incoming stock.\n"
    status, imported = web.handle_project_api_post(
        workspace, "/api/projects/import", {"root": str(verified_clone_root(workspace, "entry-1"))})
    assert status == 201
    replay = start_clone(*args, retry=True)
    assert replay == result
    status, reopened = web.handle_project_api_post(workspace, "/api/projects/import", {"root": replay["root"]})
    assert status == 200 and reopened["home_url"] == imported["home_url"] == "/projects/INVENTORY/work"
    with pytest.raises(ProjectImportError, match="different repository or destination"):
        start_clone(workspace, "entry-1", str(source), str(tmp_path / "other"))
    subprocess.run(["git", "-C", str(target), "remote", "set-url", "origin", str(tmp_path / "other-source")], check=True)
    with pytest.raises(ProjectImportError, match="Git source changed"):
        verified_clone_root(workspace, "entry-1")


def test_clone_conflict_preserves_foreign_directory(tmp_path):
    target = tmp_path / "occupied"
    target.mkdir()
    (target / "keep").write_text("owner")
    ws = tmp_path / "workspace"
    start_clone(ws, "conflict", str(tmp_path / "source"), str(target))
    result = _settled(ws, "conflict")
    assert result["error"] == "clone_destination_exists" and result["root_identity"] is None
    assert list(target.iterdir()) == [target / "keep"]
    assert (target / "keep").read_text() == "owner"


def test_clone_keeps_separately_configured_operator_inputs_outside_its_destination(tmp_path, monkeypatch):
    inputs = tmp_path / "operator-inputs"
    inputs.mkdir()
    monkeypatch.setenv("GOODTEAM_TASK_INPUT_STATE_DIR", str(inputs))
    workspace = tmp_path / "workspace"
    with pytest.raises(ProjectImportError) as error:
        start_clone(workspace, "operator-inputs", str(tmp_path / "source"), str(inputs / "checkout"))
    assert error.value.code == "project_workspace_not_isolated"
    assert not list(inputs.iterdir()) and not workspace.exists()


def test_cancel_owns_the_live_git_process_and_retry_reuses_the_request(tmp_path, monkeypatch):
    # Hold an actual Git HTTPS connection during its TLS handshake.
    # The socket sends no data and uses neither user credentials nor an external network.
    connected, release = threading.Event(), threading.Event()

    class SilentOrigin(BaseHTTPRequestHandler):
        def handle(self):
            connected.set()
            release.wait(10)

    server = ThreadingHTTPServer(("127.0.0.1", 0), SilentOrigin)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = f"127.0.0.1:{server.server_port}"
    monkeypatch.setenv("GOODTEAM_PROJECT_GIT_HOSTS", host)
    workspace, root = tmp_path / "workspace", tmp_path / "clone"
    args = workspace, "slow", f"https://{host}/test/repo", str(root)
    try:
        first = start_clone(*args)
        assert connected.wait(5)
        assert clone_status(workspace, "slow", cancel=True)["stop_requested"]
        stopped = _settled(workspace, "slow")
        assert stopped["status"] == "cancelled" and stopped["revision"] is None
        assert start_clone(*args)["attempt_id"] == first["attempt_id"]
        connected.clear()
        retried = start_clone(*args, retry=True)
        assert retried["attempt_id"] != first["attempt_id"]
        assert connected.wait(5)
        assert clone_status(workspace, "slow", cancel=True)["stop_requested"]
        stopped_again = _settled(workspace, "slow")
        assert stopped_again["status"] == "cancelled"
        assert stopped_again["root_identity"] is None
        assert not root.exists()
        assert not list(tmp_path.glob(".goodteam-clone-*"))
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_cancelled_checkout_retries_without_removing_foreign_destination(tmp_path, monkeypatch):
    source, target, ws = tmp_path / "source", tmp_path / "target", tmp_path / "workspace"
    expected = _seed(source)
    transfer = project_clone._transfer
    written, release = threading.Event(), threading.Event()

    def stop_at_checkout(receipt, dest, lease, observe):
        transfer(receipt, dest, lease, observe)
        assert "brief.txt" in project_clone.os.listdir(dest)
        written.set()
        assert release.wait(10)
        observe()

    monkeypatch.setattr(project_clone, "_transfer", stop_at_checkout)
    args = ws, "cancel-checkout", str(source), str(target)
    first = start_clone(*args)
    try:
        assert written.wait(10)
        assert clone_status(ws, "cancel-checkout", cancel=True)["stop_requested"]
    finally:
        release.set()
    assert _settled(ws, "cancel-checkout")["status"] == "cancelled"
    assert not target.exists() and not list(tmp_path.glob(".goodteam-clone-*"))
    monkeypatch.setattr(project_clone, "_transfer", transfer)
    target.mkdir()
    (target / "keep").write_text("owner")
    start_clone(*args, retry=True)
    assert _settled(ws, "cancel-checkout")["error"] == "clone_destination_exists"
    assert (target / "keep").read_text() == "owner"
    (target / "keep").unlink()
    target.rmdir()
    assert start_clone(*args, retry=True)["attempt_id"] != first["attempt_id"]
    assert _settled(ws, "cancel-checkout")["revision"] == expected


def test_restart_finishes_the_verified_transfer_without_a_second_clone(tmp_path):
    source, target, ws = tmp_path / "source", tmp_path / "target", tmp_path / "workspace"
    expected = _seed(source)
    first = start_clone(ws, "restart", str(source), str(target))
    assert _settled(ws, "restart")["revision"] == expected
    # Restore the real durable checkpoint immediately after the child exited.
    with project_clone.directory(project_clone._record_dir(ws, "restart")) as fd:
        project_clone._update(fd, status="verifying", revision=None, branch=None)
    recovered = clone_status(ws, "restart")
    assert (recovered["status"], recovered["attempt_id"], recovered["revision"]) == ("cloned", first["attempt_id"], expected)
    assert verified_clone_root(ws, "restart") == target.resolve()

    interrupted = start_clone(ws, "before-publication", str(source), str(tmp_path / "later"))
    assert _settled(ws, "before-publication")["status"] == "cloned"
    staging = tmp_path / (".goodteam-clone-" + interrupted["attempt_id"])
    staging.mkdir()
    (tmp_path / "later").rename(staging / "checkout")
    with project_clone.directory(tmp_path) as parent, project_clone.directory(
        project_clone._record_dir(ws, "before-publication")
    ) as fd:
        project_clone._update(fd, status="verifying", revision=None, branch=None,
                              staging_identity=project_clone._directory_identity(parent, staging.name))
    assert clone_status(ws, "before-publication")["status"] == "interrupted"
    start_clone(ws, "before-publication", str(source), str(tmp_path / "later"), retry=True)
    assert _settled(ws, "before-publication")["revision"] == expected
    assert not staging.exists()


def test_workspace_import_binds_only_selected_messages_and_opens_original_project(tmp_path, monkeypatch):
    from goodteam_os import workspace_bot

    workspace, source, checkout = tmp_path / "workspace", tmp_path / "source", tmp_path / "checkout"
    revision = _seed(source)
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setattr(workspace_bot, "run_workspace_turn", lambda _history, _files, **_: {
        "text": "Choose the checkout destination.", "project_name": "Inventory",
        "entry_kind": "clone_git_project", "source": str(source), "thread_id": "fixture-thread", "turn_id": "fixture-turn",
    })

    def post(path, data):
        status, body = web.handle_project_api_post(workspace, f"/api/workspace/{path}", data)
        assert status < 300
        return status, body

    _, first = post("chat/messages", {"message_id": "inventory", "text": f"Clone {source} for inventory."})
    suggestion = first["session"]["timeline"][-1]["details"]["entry_action"]
    assert suggestion["kind"] == "clone_git_project" and suggestion["source"] == str(source)
    status, started = post("projects", {
        "operation_id": "git-entry", "action": suggestion["kind"], "source": suggestion["source"],
        "destination": str(checkout), "source_message_ids": suggestion["source_message_ids"],
    })
    assert status == 202
    assert _settled(workspace, "git-entry")["revision"] == revision
    _, observation = web.handle_project_api_get(workspace, "/api/workspace/projects/git-entry")
    assert observation["clone"]["attempt_id"] == started["clone"]["attempt_id"]
    assert observation["clone"]["status"] == "cloned"
    assert web.handle_project_api_get(workspace, "/api/projects")[1]["projects"] == []
    post("chat/messages", {"message_id": "other", "text": "Create the recipes documentation."})
    local_import = {"operation_id": "local-entry", "action": "import_local_project", "root": str(local)}
    _, second = post("projects", {**local_import, "source_message_ids": ["other"]})
    session_b = TaskAssistantSessionStore(workspace, second["project"]["project_key"])
    assert session_b.read()["workspace_binding"]["source_message_ids"] == ["other"]
    assert second["session"]["entry_operations"]["git-entry"]["status"] != "completed"

    _, first = post("projects/git-entry/complete", {})
    key = first["project"]["project_key"]
    session_a = TaskAssistantSessionStore(workspace, key)
    assert session_a.read()["workspace_binding"]["source_message_ids"] == ["inventory"]
    assert first["session"]["available_source_message_ids"] == []
    assert first["session"]["active_project"]["project_key"] == second["project"]["project_key"]
    assert post("projects/git-entry/complete", {})[1]["project"] == first["project"]
    with pytest.raises(web.ProjectApiError) as error:
        post("projects", {**local_import, "operation_id": "other-local-entry", "source_message_ids": ["inventory"]})
    assert error.value.code == "source_messages_unavailable"
    with pytest.raises(web.ProjectApiError) as error:
        post("projects", {**local_import, "root": str(source), "source_message_ids": ["other"]})
    assert error.value.code == "entry_operation_conflict"
    assert session_b.read()["workspace_binding"]["source_message_ids"] == ["other"]
    _, reopened = post("projects", {"operation_id": "continue-entry", "action": "open_registered_project",
                                    "project_key": key})
    assert reopened["project"]["project_key"] == key and reopened["home_url"] == first["home_url"]
    assert reopened["project"]["config_path"] == first["project"]["config_path"]
    assert session_a.read()["workspace_binding"]["source_message_ids"] == ["inventory"]
    subprocess.run(["git", "-C", str(checkout), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "-qm", "Normal project change"], check=True)
    assert post("projects/git-entry/complete", {})[1]["project"] == first["project"]
    checkout.rename(tmp_path / "former-checkout")
    checkout.mkdir()
    with pytest.raises(web.ProjectApiError) as error:
        post("projects/git-entry/complete", {})
    assert error.value.code == "project_root_changed"


def test_workspace_entries_respect_external_active_and_removed_registrations(tmp_path):
    from goodteam_os.project_registry import ProjectRegistry
    from goodteam_os.projects import build_registered_project_config

    workspace = tmp_path / "operator"
    configs = tmp_path / "external"
    configs.mkdir()
    registry = ProjectRegistry()

    def external_config(key, root, *, removed=False):
        config = configs / f"{key.lower()}.local.yaml"
        config.write_text(build_registered_project_config(key, key.title(), root), encoding="utf-8")
        registry.register_project(config, root=root, key=key)
        if removed:
            registry.set_configs_removed([config], removed=True)
        return config

    def submit(entry, action, **fields):
        return web.handle_project_api_post(workspace, "/api/workspace/projects", {
            "operation_id": entry, "action": action, **fields,
        })

    local = tmp_path / "local"
    local.mkdir()
    local_config = external_config("LOCAL", local)
    local_contents = local_config.read_bytes()
    status, reimported = submit("local-existing", "import_local_project", root=str(local), display_name="Different")
    assert status == 200 and reimported["project"]["config_path"] == str(local_config)
    assert not (workspace / "projects").exists()

    source = tmp_path / "source"
    checkout = tmp_path / "checkout"
    _seed(source)
    assert submit("clone-existing", "clone_git_project", source=str(source), destination=str(checkout))[0] == 202
    assert _settled(workspace, "clone-existing")["status"] == "cloned"
    # Resolve the shared registry at completion, after the user approved the transfer.
    removed_config = external_config("CHECKOUT", checkout, removed=True)
    removed_contents = removed_config.read_bytes()
    assert removed_config not in registry.list_registered_configs()
    status, completed = web.handle_project_api_post(workspace, "/api/workspace/projects/clone-existing/complete", {})
    assert status == 200 and completed["project"]["config_path"] == str(removed_config)
    assert removed_config in registry.list_registered_configs()

    other = tmp_path / "other"
    other.mkdir()
    second_key = external_config("LOCAL-2", tmp_path / "unrelated", removed=True)
    status, imported = submit("local-new", "import_local_project", root=str(other), display_name="Local")
    assert status == 201 and imported["project"]["project_key"] == "LOCAL-3"
    assert second_key not in registry.list_registered_configs()
    assert local_config.read_bytes() == local_contents and removed_config.read_bytes() == removed_contents
