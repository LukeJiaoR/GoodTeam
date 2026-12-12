"""[INPUT]: 团队存储、Manager 运行配置和独立项目目录。
[OUTPUT]: 验证 Team 配置、迁移、默认启动和推理档位。
[POS]: 通过团队配置验证 Manager 启动边界。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from copy import deepcopy
from pathlib import Path

import pytest

from goodteam_os.manager_execution import _configured_manager_model, _manager_settings
from goodteam_os.projects import load_project_target
from goodteam_os.team_control_plane import (
    TeamControlPlaneError, TeamControlPlaneStore, build_team_capability_view,
    build_team_state_from_legacy_config, ensure_team_state, resolve_worker_from_state,
)
from goodteam_os.web import handle_project_api_post


def test_team_commands_persist_manager_settings_and_worker_count(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = tmp_path / "workspace"
    status, imported = handle_project_api_post(
        workspace, "/api/projects/import", {"root": str(repo), "project_key": "DEMO"},
    )
    assert status == 201
    config = Path(imported["project"]["config_path"])
    original_config = config.read_bytes()

    manager = {"reasoning_depth": "high", "additional_prompt": '优先审查 "变化"。\n保留上下文。'}
    status, result = handle_project_api_post(workspace, "/api/projects/DEMO/team/commands", {
        "commands": [
            {"kind": "change_manager_runtime", **manager},
            {"kind": "initialize_worker", "role": "research", "runtime": {"provider": "fake"}},
        ],
    })
    assert status == 200 and result["changed"]
    team = result["team"]
    assert {field: team["manager"]["runtime"][field] for field in manager} == manager
    research = next(item for item in team["roles"] if item["role"] == "research")
    assert [worker["id"] for worker in research["workers"] if worker["lifecycle"] == "active"] == [
        "research-a", "research-b",
    ]
    assert config.read_bytes() == original_config
    assert _manager_settings(load_project_target(config)) == manager
    persisted = TeamControlPlaneStore(workspace, "DEMO").read()
    assert resolve_worker_from_state(persisted, "research")["desired_instances"] == 2


def test_real_manager_runtime_migrates_without_replacing_worker_backends(tmp_path, monkeypatch):
    store = TeamControlPlaneStore(tmp_path, "DEMO")
    config = tmp_path / "demo.yaml"
    config.write_text("""key: DEMO
worker_backend:
  mode: pi
workers:
  orchestrator: pi
  implementation: claude
role_model_overrides:
  orchestrator: pi:chosen-model
worker_type_settings:
  orchestrator:
    reasoning_depth: high
    additional_prompt: Keep context.
    desired_instances: 7
""")
    original_config = config.read_bytes()
    target = load_project_target(config)
    state = ensure_team_state(tmp_path, "DEMO", config)
    assert config.read_bytes() == original_config
    runtime = state["manager"]["runtime"]
    assert runtime == dict(provider="codex", model="chosen-model", reasoning_depth="high", additional_prompt="Keep context.")
    assert next(item for item in state["workers"] if item["role"] == "implementation")["runtime"]["provider"] == "claude"
    manager = resolve_worker_from_state(state, "orchestrator")
    assert manager["adapter"] == "codex" and manager["runtime_kind"] == "app_server"
    assert "desired_instances" not in manager
    for runtime_target in (target, {**target, "team_control_plane": state}):
        assert "desired_instances" not in _manager_settings(runtime_target)
    assert build_team_capability_view(state)["manager"]["runtime_kind"] == "app_server"
    assert build_team_state_from_legacy_config("FIXTURE", {"worker_backend": {"mode": "fake"}})["manager"]["runtime"]["provider"] == "fake"
    historical = deepcopy(state)
    historical["manager"]["runtime"]["provider"] = "pi"
    assert resolve_worker_from_state(historical, "orchestrator")["adapter"] == "codex"
    assert historical["manager"]["runtime"]["provider"] == "pi"

    with pytest.raises(TeamControlPlaneError, match="Codex app-server and CodeBuddy ACP"):
        store.execute([{"kind": "change_manager_runtime", "provider": "pi"}], actor="user", surface="team_ui")
    def no_worker_catalog(_provider):
        pytest.fail("Manager must not use Worker catalog discovery")

    monkeypatch.setattr("goodteam_os.model_discovery.discover", no_worker_catalog)
    changed = store.execute([{"kind": "change_manager_runtime", "provider": "codex", "model": "another-model",
                              "reasoning_depth": "xhigh", "additional_prompt": "Retain context and coordinate."}],
                            actor="user", surface="team_ui")
    assert changed["changed"] and changed["team"]["manager"]["runtime"]["model"] == "another-model"
    assert changed["team"]["manager"]["runtime"]["reasoning_depth"] == "xhigh"
    assert _configured_manager_model(load_project_target(config), codex_connection=None) == "codex:another-model"

    models = tmp_path / "model-profiles.yaml"
    models.write_text("profiles:\n  balanced:\n    orchestrator:\n      primary: codex:profile-default\n")
    monkeypatch.setenv("GOODTEAM_MODEL_CONFIG", str(models))
    store.execute([{"kind": "change_manager_runtime", "model": ""}], actor="user", surface="team_ui")
    assert _configured_manager_model(load_project_target(config), codex_connection=None) == "codex:profile-default"

    switched = store.execute([{"kind": "change_manager_runtime", "provider": "codebuddy"}],
                             actor="user", surface="team_ui")
    assert switched["team"]["manager"]["runtime_kind"] == "acp"
    assert switched["team"]["manager"]["runtime"]["model"] == ""
    assert switched["team"]["manager"]["runtime"]["reasoning_depth"] == "default"
    assert switched["team"]["manager"]["providers"] == ["codex", "codebuddy"]
    assert load_project_target(config)["worker_backend"]["mode"] == "pi"
    assert resolve_worker_from_state(store.read(), "implementation")["adapter"] == "claude"
    assert config.read_bytes() == original_config



def test_local_manager_starts_with_legacy_disabled_setting(tmp_path, monkeypatch):
    from goodteam_os.manager_app_server import ManagerAppServer

    root = tmp_path / "repo"
    root.mkdir()
    config = tmp_path / "projects" / "demo.yaml"
    config.parent.mkdir()
    config.write_text(f"key: DEMO\nrepos:\n  root: {root}\nworker_backend:\n  mode: codex\n")
    store = TeamControlPlaneStore(tmp_path, "DEMO")
    store.load_or_migrate(legacy_target={"worker_backend": {"mode": "codex"}})
    runtime = ManagerAppServer(config, "DEMO")
    state = store.read()
    state["manager"]["runtime"]["trust_local_codex"] = False
    store._write_state(state)
    monkeypatch.setenv("GOODTEAM_CODEX_PATH", str(tmp_path / "codex"))
    argv, _env, public, _fingerprint = runtime._runtime_config()
    assert argv == [str(tmp_path / "codex"), "app-server"]
    assert public["provider_authority"] == "native_managed"
    assert "trust_local_codex" not in store.read()["manager"]["runtime"]
    assert public["reasoning_depth"] == "high"
    store.execute([{"kind": "change_manager_runtime", "reasoning_depth": "medium"}],
                  actor="user", surface="team_ui")
    assert runtime._runtime_config()[2]["reasoning_depth"] == "medium"
