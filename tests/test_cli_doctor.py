import json
import os
import subprocess
import sys
from textwrap import dedent

from goodteam_os.workers import discover_installed_agents


def test_cli_doctor_reports_project_target(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    project_config = tmp_path / "project.local.yaml"
    project_config.write_text(
        f"name: Real Product\nkey: REAL\nrepos:\n  docs: {docs}\nworkers:\n  backend: codex\n",
        encoding="utf-8",
    )
    command = [
        sys.executable,
        "-m",
        "goodteam_os.cli",
        "doctor",
        "--project-config",
        str(project_config),
    ]

    completed = subprocess.run(command, check=True, capture_output=True, text=True)
    payload = json.loads(completed.stdout)

    assert payload["project"]["key"] == "REAL"
    assert payload["repos"]["docs"]["path"] == str(docs)
    assert "codex" in payload["workers"]["backend"]["command"]


def test_cli_doctor_requires_project_config():
    command = [
        sys.executable,
        "-m",
        "goodteam_os.cli",
        "doctor",
    ]

    completed = subprocess.run(command, capture_output=True, text=True)

    assert completed.returncode == 2
    assert "--project-config" in completed.stderr


def test_doctor_reads_team_from_the_exact_config_and_workspace(tmp_path, monkeypatch, capsys):
    from goodteam_os.cli import main
    from goodteam_os.project_import import _readiness_write
    from goodteam_os.project_registry import ProjectRegistry
    from goodteam_os.team_control_plane import execute_team_commands

    root = tmp_path / "repo"
    root.mkdir()
    workspace = tmp_path / "team-workspace"
    config_dir = tmp_path / "external-config"
    config_dir.mkdir()
    config = config_dir / "legacy.yaml"
    other = tmp_path / "other-workspace"
    other_config = other / "projects/demo.local.yaml"
    other_config.parent.mkdir(parents=True)
    other_root = tmp_path / "other-repo"
    other_root.mkdir()
    config.write_text(f"key: DEMO\nrepos:\n  root: {root}\nworker_backend:\n  mode: fake\n"
                      "workers:\n  implementation: fake\n")
    other_config.write_text(f"key: DEMO\nrepos:\n  root: {other_root}\nworker_backend:\n  mode: fake\n")
    before = config.read_bytes()
    registry = ProjectRegistry()
    registry.register_project(config, key="DEMO", root=root, state_path=workspace / "state/projects/DEMO")
    monkeypatch.setattr("goodteam_os.projects.worker_backend_doctor", lambda mode: {"mode": mode, "ready": True})
    for location, project_config, provider in ((workspace, config, "noop"), (other, other_config, "human")):
        execute_team_commands(location, "DEMO", [
            {"kind": "change_worker_runtime", "worker_id": "implementation-a", "provider": provider},
        ], actor="user", surface="team_ui", config_path=project_config)
    for location, project_root in ((workspace, root), (other, other_root)):
        with _readiness_write(location, project_root, "DEMO") as store:
            store.initialize("DEMO", project_root)

    def route(path, location=None):
        arguments = ["doctor", "--project-config", str(path)]
        if location is not None:
            arguments += ["--workspace", str(location)]
        assert main(arguments) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["worker_backend_preflight"]["mode"] == "fake"
        return result["role_worker_backends"]["implementation"]

    assert route(config) == route(config, workspace) == "noop"
    assert route(config, other) == "fake"
    assert route(other_config) == "human"

    monkeypatch.setenv("GOODTEAM_PROJECTS_REGISTRY", str(config_dir / "legacy-registry.json"))
    ProjectRegistry().register_project(config, key="DEMO", root=root)
    assert route(config) == "fake"
    assert route(config, workspace) == "noop"
    assert route(config, other) == "fake"
    assert config.read_bytes() == before


def test_codebuddy_model_discovery_uses_a_disposable_native_session(tmp_path, monkeypatch):
    cli = tmp_path / "codebuddy"
    cli.write_text(f"#!{sys.executable}\n" + dedent("""\
        import json
        import os
        from pathlib import Path
        import sys

        assert "--no-session-persistence" in sys.argv

        def options(model, levels):
            return [{"id": "model", "currentValue": model},
                    {"id": "thought_level", "currentValue": "enabled",
                     "options": [{"value": level} for level in [*levels, "enabled"]]}]

        for line in sys.stdin:
            request = json.loads(line)
            if request["method"] == "initialize":
                result = {"protocolVersion": 1}
            elif request["method"] == "session/new":
                assert request["params"] == {"cwd": str(Path.cwd()), "mcpServers": []}
                assert Path(os.environ["CODEBUDDY_CONFIG_DIR"]).parent == Path.cwd()
                result = {"sessionId": "catalog", "configOptions": options("alternate", ["low", "high", "max"]), "models": {
                    "currentModelId": "alternate",
                    "availableModels": [{"modelId": "standard"}, {"modelId": "alternate"}],
                }}
            else:
                assert request["method"] == "session/set_config_option"
                assert request["params"] == {"sessionId": "catalog", "configId": "model", "value": "standard"}
                result = {"configOptions": options("standard", ["high"])}
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
        """))
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)

    agent, = discover_installed_agents("codebuddy")

    assert agent["backend"] == "codebuddy"
    assert agent["models_source"] == "live"
    assert agent["models"] == ["standard", "alternate"]
    assert agent["model_default"] == "alternate"
    assert agent["model_capabilities"] == {
        "standard": {"reasoning_depths": ["high"], "reasoning_default": "enabled"},
        "alternate": {"reasoning_depths": ["low", "high", "max"], "reasoning_default": "enabled"},
    }
