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


def test_cancel_owns_the_live_git_process_and_retry_reuses_the_directory(tmp_path, monkeypatch):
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
        assert stopped_again["root_identity"] == stopped["root_identity"]
        assert stopped_again["root_identity"]["inode"] == root.stat().st_ino
    finally:
        release.set()
        server.shutdown()
        server.server_close()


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
