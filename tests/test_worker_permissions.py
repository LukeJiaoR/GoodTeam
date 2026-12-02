"""Exercise the same confirmed scope for foreground and automatic Worker work."""
import json
import os
from pathlib import Path
import sys

import pytest

from goodteam_os.assistant_queue import project_task_proposal
from goodteam_os.goal_continuation import authority_snapshot
from goodteam_os.project_iteration_execution import _runtime_tracks, iteration_batch_report, run_queued_iteration_batch
from goodteam_os.project_registry import ProjectRegistry
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore
from goodteam_os.team_control_plane import execute_team_commands
from test_dispatch_isolation import repository


def test_confirmed_codex_qa_binds_permissions_and_keeps_source_scope_empty(tmp_path, monkeypatch):
    source = repository(tmp_path / "source")
    config = tmp_path / "projects/demo.local.yaml"
    config.parent.mkdir()
    config.write_text(f"key: DEMO\nrepos:\n  root: {source}\nworker_backend:\n  mode: codex\n")
    ProjectRegistry().register_project(config, root=source, key="DEMO")
    binary = tmp_path / "bin/codex"
    binary.parent.mkdir()
    binary.write_text(f"#!{sys.executable}\n" + r'''
import json, os, sys
from pathlib import Path
if '--version' in sys.argv:
    print('codex fixture')
    raise SystemExit(0)
if '--help' in sys.argv:
    print('--approve-for-me')
    raise SystemExit(0)
assert 'approval_policy="on-request"' in sys.argv
assert 'approvals_reviewer="auto_review"' in sys.argv
assert sys.argv[sys.argv.index('--sandbox') + 1] == 'workspace-write'
assert 'Candidate QA' in sys.stdin.read()
Path('README.md').write_text('Unauthorized source change\n')
cwd = str(Path.cwd())
sessions = Path(os.environ['CODEX_HOME']) / 'sessions/2026/12/02'
sessions.mkdir(parents=True)
root_id = 'fixture-main'
def write(name, records):
    (sessions / ('rollout-' + name + '.jsonl')).write_text(''.join(json.dumps(row) + '\n' for row in records))
write('main', [
    {'type': 'session_meta', 'payload': {'source': 'exec', 'id': root_id, 'cwd': cwd}},
    {'type': 'turn_context', 'payload': {'cwd': cwd, 'sandbox_policy': {'type': 'workspace-write'}}},
    {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_id': root_id,
                                     'thread_settings': {'approval_policy': 'on-request', 'approvals_reviewer': 'auto_review'}}},
])
write('guardian', [
    {'type': 'session_meta', 'payload': {'thread_source': 'guardian_review', 'parent_thread_id': root_id}},
    {'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': '{"outcome":"allow"}'}},
])
print(json.dumps({'type': 'thread.started', 'thread_id': root_id}))
Path(sys.argv[sys.argv.index('--output-last-message') + 1]).write_text('Candidate QA result.')
''')
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.delenv("GOODTEAM_CODEX_SANDBOX_MODE", raising=False)
    task = LocalTaskStore(source, "DEMO").create_task(title="Candidate QA", description="Run tests and report evidence.",
        role="qa", write_domains=[], runtime_permissions={"approval": "auto_review"})
    proposal = project_task_proposal(task, proposal_id="fixture-qa", text=task["description"],
                                     source="manual", source_message_ids=[])
    request = (tmp_path, config, "DEMO", source, [task], [proposal])
    with pytest.raises(ValueError, match="Manager selection"):
        _runtime_tracks(*request)
    historical = authority_snapshot(tmp_path, "DEMO", config, source)
    execute_team_commands(tmp_path, "DEMO", [
        {"kind": "set_project_worker_permissions", "permissions": {"sandbox": "workspace-write"}},
        {"kind": "set_role_worker_permissions", "role": "qa",
         "permissions": {"mode": "manager", "values": {"approval": "auto_review"}}},
    ], actor="user", surface="team_ui", config_path=config)
    with pytest.raises(ValueError, match="Confirm a continuation"):
        _runtime_tracks(*request, expected_authority=historical)
    authority = authority_snapshot(tmp_path, "DEMO", config, source)
    same_settings = _runtime_tracks(*request, expected_authority=authority)[0]["worker_permissions"]
    assert same_settings == _runtime_tracks(*request)[0]["worker_permissions"]
    assert same_settings["sources"] == {"sandbox": "project", "approval": "manager"}
    from goodteam_os.dispatch_methods import configured_codex

    read_only = {**task, "runtime_permissions": {"sandbox": "read-only", "approval": "never"}}
    readonly_track = _runtime_tracks(tmp_path, config, "DEMO", source, [read_only], [proposal])[0]
    assert readonly_track["worker_permissions"]["sandbox"] == "read-only"
    assert configured_codex(readonly_track)
    assert not configured_codex({**readonly_track, "execution_policy": "read_only"})
    from goodteam_os.workers import _codex_build_command, _command_with_execution_policy

    command = _command_with_execution_policy(_codex_build_command("codex", "fixture", source, source / "report"),
        adapter="codex", execution_policy="standard", worker_permissions=readonly_track["worker_permissions"])
    assert 'approval_policy="never"' in command and 'sandbox_mode="read-only"' in command
    assert "--ignore-rules" in command
    store = TaskAssistantSessionStore(tmp_path, "DEMO")
    store._mutate(lambda current: {**current, "queued_task_proposals": [proposal]})
    scope = dict(workspace=tmp_path, project_key="DEMO", root=source)
    args = {**scope, "project_config": config, "proposal_ids": [proposal["id"]],
            "expected_revisions": {proposal["id"]: 1}, "confirmed": True}
    result = run_queued_iteration_batch(**args)
    original_run = result["run_id"]
    job = iteration_batch_report(**scope, run_id=original_run)["jobs"][0]
    assert job["status"] == "completed"
    assert job["changed_files"] == ["README.md"] and job["write_scope_verified"] is False
    assert job["outcome"] == "needs_human"
    native = job["invocation_evidence"]["native_permission_observation"]
    assert native == {"sandbox": "workspace-write", "approval_policy": "on-request",
                      "approvals_reviewer": "auto_review", "approval_decisions": ["allow"]}
    execute_team_commands(tmp_path, "DEMO", [
        {"kind": "set_role_worker_permissions", "role": "qa", "permissions": {"mode": "inherit"}},
    ], actor="user", surface="team_ui", config_path=config)
    writer = {"role": "implementation", "write_domains": ["README.md"], "runtime_permissions": {}}
    with pytest.raises(ValueError, match="Confirm a continuation"):
        _runtime_tracks(tmp_path, config, "DEMO", source, [writer], [{}], expected_authority=authority)
    assert run_queued_iteration_batch(**args)["run_id"] == original_run
    saved_job = Path(job["status_path"]).with_name("job.json")
    assert json.loads(saved_job.read_text())["worker_permissions"] == same_settings


def test_permissions_commands_require_local_team_authority(tmp_path):
    from types import SimpleNamespace

    from goodteam_os import web
    from goodteam_os.team_control_plane import TeamControlPlaneError

    endpoint = "/api/projects/DEMO/team/commands"
    commands = [{"kind": "set_project_worker_permissions", "permissions": {"approval": "auto_review"}}]
    request = {"commands": commands, "local_worker_permissions_authorized": True}
    with pytest.raises(web.ProjectApiError, match="local GoodTeam origin"):
        web.handle_project_api_post(tmp_path, endpoint, request)
    request_info = SimpleNamespace(client_address=("192.0.2.1", 1234),
        headers={"Host": "localhost:8788", "Origin": "http://localhost:8788", "Content-Type": "application/json"},
        server=SimpleNamespace(server_address=("0.0.0.0", 8788), server_port=8788))
    with pytest.raises(web.ProjectApiError, match="local GoodTeam origin"):
        web._check_local_settings_request(request_info, endpoint, worker_permissions=True)
    request_info.client_address = ("127.0.0.1", 1234)
    web._check_local_settings_request(request_info, endpoint, worker_permissions=True)
    from goodteam_os.team_control_plane import TeamControlPlaneStore

    with pytest.raises(TeamControlPlaneError, match="directly from local Team"):
        TeamControlPlaneStore(tmp_path, "DEMO").execute(commands, actor="user", surface="manager_conversation")
