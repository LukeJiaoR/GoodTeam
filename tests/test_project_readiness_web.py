from __future__ import annotations

import json
from pathlib import Path

import pytest

from goodteam_os import web
from goodteam_os.project_import import ProjectImportError, confirm_project_mode, import_project
from goodteam_os.project_readiness import ProjectReadinessStore


def test_import_reopens_the_registered_directory_across_project_catalogs(tmp_path):
    root = tmp_path / "inventory"
    root.mkdir()
    workspace = tmp_path / "first"
    status, first = web.handle_project_api_post(
        workspace, "/api/projects/import", {"root": str(root), "project_key": "STOCKROOM"},
    )
    assert status == 201
    config_path = Path(first["project"]["config_path"])
    readiness_path = workspace / "state" / "projects" / "STOCKROOM" / "readiness.json"
    original_config = config_path.read_bytes()
    original_readiness = readiness_path.read_bytes()

    assert web.handle_project_api_post(
        workspace, "/api/projects/STOCKROOM/remove", {"root": str(root.resolve())},
    ) == (200, {"removed": True, "project_key": "STOCKROOM"})
    assert web.handle_project_api_get(workspace, "/api/projects") == (200, {"projects": []})
    assert config_path.read_bytes() == original_config
    assert readiness_path.read_bytes() == original_readiness

    second = tmp_path / "second"
    status, reopened = web.handle_project_api_post(second, "/api/projects/import", {"root": str(root)})
    assert status == 200
    assert reopened["project"] == first["project"]
    assert reopened["home_url"] == first["home_url"] == "/projects/STOCKROOM/work"
    list_status, projects = web.handle_project_api_get(second, "/api/projects")
    assert list_status == 200
    assert [entry["project"]["project_key"] for entry in projects["projects"]] == ["STOCKROOM"]
    assert list(root.iterdir()) == []


def _sync_dispatch(
    _executor,
    key: str,
    root: Path,
    execution_id: str,
    attempt: int,
    runner,
    _background: bool,
) -> None:
    runner(key, root, execution_id, attempt)


@pytest.fixture
def synchronous_ready_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web.ProjectReadinessExecutor, "_dispatch", _sync_dispatch)
    monkeypatch.setattr(
        web.ProjectReadinessExecutor,
        "_default_preflight",
        lambda _self, _key: {
            "status": "ready",
            "mode": "fake",
            "local_only": True,
            "external_invocation": False,
            "message": "ready",
        },
    )


def test_existing_readiness_api_confirms_commands_and_constraints(
    tmp_path: Path,
    synchronous_ready_executor: None,
) -> None:
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    (root / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite", "test": "vitest"}}),
        encoding="utf-8",
    )
    imported = import_project(workspace, str(root))
    key = imported["project"]["project_key"]
    confirm_project_mode(workspace, key, root, "existing_project")

    start_status, started = web.handle_project_api_post(
        workspace,
        f"/api/projects/{key}/readiness/start",
        {"inputs": {}, "idempotency_key": "browser-action-1"},
    )
    assert start_status == 202
    assert started["readiness"]["execution"]["status"] == "needs_input"
    command_step = next(
        step
        for step in started["readiness"]["steps"]
        if step["id"] == "command_verification"
    )
    command_ids = [item["id"] for item in command_step["input_requirements"]["commands"]]

    _status, awaiting_constraints = web.handle_project_api_post(
        workspace,
        f"/api/projects/{key}/readiness/input",
        {
            "step_id": "command_verification",
            "values": {"confirmed_command_ids": command_ids},
        },
    )
    assert awaiting_constraints["readiness"]["execution"]["current_step_id"] == "constraints_confirmation"

    _status, ready = web.handle_project_api_post(
        workspace,
        f"/api/projects/{key}/readiness/input",
        {
            "step_id": "constraints_confirmation",
            "values": {"confirmed": True},
        },
    )
    assert ready["readiness"]["lifecycle"] == "ready"


def test_new_project_api_persists_brief_and_never_writes_target(
    tmp_path: Path,
    synchronous_ready_executor: None,
) -> None:
    workspace = tmp_path / "workspace"
    root = tmp_path / "empty"
    root.mkdir()
    key = import_project(workspace, str(root))["project"]["project_key"]
    confirm_project_mode(workspace, key, root, "new_project")

    status, home = web.handle_project_api_post(
        workspace,
        f"/api/projects/{key}/readiness/start",
        {
            "idempotency_key": "new-1",
            "inputs": {
                "goal": "Build GoodTeam",
                "brief": "A project-ready workspace",
                "tech_preferences": "Python, React",
                "constraints": "Local first",
                "prohibited_operations": "No install without approval",
            },
        },
    )

    assert status == 202
    assert home["readiness"]["lifecycle"] == "ready"
    assert home["readiness"]["inputs"]["brief"] == "A project-ready workspace"
    assert list(root.iterdir()) == []


def test_failed_preflight_can_retry_and_wait_for_confirmation(tmp_path):
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    key = import_project(workspace, str(root))["project"]["project_key"]
    confirm_project_mode(workspace, key, root, "new_project")
    reports = iter([{"status": "fail", "message": "offline"}, {"status": "warn", "message": "check manually"}])
    executor = web.ProjectReadinessExecutor(workspace, preflight=lambda _key: next(reports))

    failed = executor.start(key, root, {"goal": "Build", "brief": "Local project"}, background=False)
    step = next(step for step in failed["steps"] if step["id"] == "worker_preflight")
    assert failed["execution"]["status"] == step["status"] == "failed"
    assert step["error"]["message"] == "offline" and step["completed_at"]
    assert step["recovery"] == ["configure_worker", "retry_readiness"]

    waiting = executor.retry(key, root, background=False)
    step = next(step for step in waiting["steps"] if step["id"] == "worker_preflight")
    assert waiting["execution"]["status"] == step["status"] == "needs_input"
    assert waiting["execution"]["attempt"] == 2 and step["completed_at"] is None
    assert step["input_requirements"]["message"] == step["error"]["message"] == "check manually"
    assert executor.artifact(key, root, step["artifact_refs"][0])["content"]["status"] == "warn"
    with pytest.raises(web.ReadinessExecutionError, match="explicitly acknowledged"):
        executor.submit_input(key, root, step["id"], {"confirmed": False}, background=False)
    assert executor.status(key, root) == waiting
    ready = executor.submit_input(key, root, step["id"], {"confirmed": True}, background=False)
    assert ready["lifecycle"] == "ready" and ready["execution"]["current_step_id"] == ""


def test_failed_mode_confirmation_restores_original_readiness_and_can_retry(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    key = import_project(workspace, str(root))["project"]["project_key"]
    path = workspace / "state" / "projects" / key / "readiness.json"
    original = path.read_bytes()
    inode = path.stat().st_ino

    def fail_verification(_store, _key):
        assert json.loads(path.read_bytes())["project_mode"] == "existing_project"
        raise OSError("verification failed")

    with monkeypatch.context() as failing:
        failing.setattr(ProjectReadinessStore, "_verify_anchored_write", fail_verification)
        with pytest.raises(OSError, match="verification failed"):
            confirm_project_mode(workspace, key, root, "existing_project")

    assert path.read_bytes() == original
    assert path.stat().st_ino == inode
    assert confirm_project_mode(workspace, key, root, "existing_project")["project_mode"] == "existing_project"


def test_readiness_step_artifact_api_uses_step_id_not_a_filesystem_path(
    tmp_path: Path,
    synchronous_ready_executor: None,
) -> None:
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    (root / "package.json").write_text('{"scripts":{"test":"vitest"}}', encoding="utf-8")
    key = import_project(workspace, str(root))["project"]["project_key"]
    confirm_project_mode(workspace, key, root, "existing_project")
    web.handle_project_api_post(
        workspace,
        f"/api/projects/{key}/readiness/start",
        {"inputs": {}, "idempotency_key": "artifact-1"},
    )

    status, artifact = web.handle_project_api_get(
        workspace,
        f"/api/projects/{key}/readiness/steps/repository_understanding/artifact",
    )

    assert status == 200
    assert artifact["project_key"] == key
    assert artifact["step_id"] == "repository_understanding"
    assert artifact["content"]["scan"]["read_only"] is True


@pytest.mark.parametrize("mutation", ["wrong_key", "wrong_root", "missing_key", "missing_root"])
def test_home_get_rejects_cross_project_readiness_binding(
    tmp_path: Path,
    mutation: str,
) -> None:
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    key = import_project(workspace, str(root))["project"]["project_key"]
    readiness_path = workspace / "state" / "projects" / key / "readiness.json"
    readiness = json.loads(readiness_path.read_text(encoding="utf-8"))
    if mutation == "wrong_key":
        readiness["project_key"] = "OTHER"
    elif mutation == "wrong_root":
        readiness["canonical_root"] = str(tmp_path / "other-private-project")
    elif mutation == "missing_key":
        readiness.pop("project_key")
    else:
        readiness.pop("canonical_root")
    readiness_path.write_text(json.dumps(readiness), encoding="utf-8")

    with pytest.raises(ProjectImportError) as captured:
        web.build_project_home(workspace, key)

    assert captured.value.code == "project_readiness_mismatch"
    assert "other-private-project" not in str(captured.value.details)


def test_project_config_key_change_between_lookup_and_load_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    key = import_project(workspace, str(root))["project"]["project_key"]
    original_lookup = web._project_config_for_key

    def change_key_after_lookup(workspace, key):
        path = original_lookup(workspace, key)
        path.write_text("key: OTHER\n", encoding="utf-8")
        return path

    monkeypatch.setattr(web, "_project_config_for_key", change_key_after_lookup)

    with pytest.raises(web.ProjectApiError) as captured:
        web._project_target_and_root(workspace, key)

    assert captured.value.code == "project_config_changed"


def test_project_list_preserves_removal_while_registry_is_unreadable(tmp_path):
    from goodteam_os.project_registry import ProjectRegistry

    config = tmp_path / "projects" / "removed.local.yaml"
    config.parent.mkdir()
    config.write_text("key: REMOVED\n")
    registry = ProjectRegistry()
    registry.set_configs_removed([config], removed=True)
    saved = registry.registry_path.read_bytes()
    registry.registry_path.write_bytes(b"{")
    with pytest.raises(web.ProjectApiError) as error:
        web.handle_project_api_get(tmp_path, "/api/projects")
    assert (error.value.status, error.value.code) == (503, "project_registry_unavailable")
    registry.registry_path.write_bytes(saved)
    assert web.handle_project_api_get(tmp_path, "/api/projects") == (200, {"projects": []})


def test_invalid_artifact_step_segment_uses_stable_error() -> None:
    with pytest.raises(web.ProjectApiError) as captured:
        web._decode_readiness_step_id("..%2Fsecret")
    assert captured.value.code == "invalid_readiness_step_id"


@pytest.mark.parametrize(
    "code",
    [
        "project_root_identity_missing",
        "project_entry_changed",
        "readiness_input_conflict",
        "readiness_retry_required",
        "readiness_step_binding_mismatch",
    ],
)
def test_readiness_conflicts_use_stable_409_envelope(code: str) -> None:
    error = web.ReadinessExecutionError(code, "conflict", recovery=["reload_project"])

    status, payload = web._project_api_error_response(error)

    assert status == 409
    assert payload["code"] == code
    assert set(payload) == {"code", "message", "details", "recovery", "request_id"}


def test_partial_inventory_api_retains_evidence_without_ready_state(
    tmp_path: Path,
    synchronous_ready_executor: None,
) -> None:
    workspace = tmp_path / "workspace"
    root = tmp_path / "repo"
    root.mkdir()
    (root / "main.py").write_text("print('ok')\n")
    (root / "large.py").write_bytes(b"x" * (8 * 1024 * 1024 + 1))
    key = import_project(workspace, str(root))["project"]["project_key"]
    confirm_project_mode(workspace, key, root, "existing_project")
    status, response = web.handle_project_api_post(
        workspace, f"/api/projects/{key}/readiness/start", {"inputs": {}},
    )
    assert status == 202
    assert response["readiness"]["execution"]["status"] == "failed"
    assert response["readiness"]["lifecycle"] != "ready"
    artifact_status, artifact = web.handle_project_api_get(
        workspace, f"/api/projects/{key}/readiness/steps/repository_understanding/artifact",
    )
    assert artifact_status == 200
    assert artifact["content"]["scan"]["snapshot_omitted_files"] == 1
