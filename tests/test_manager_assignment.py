"""[INPUT]: 模拟原生 CLI、临时 Git 项目和无 Git 的目录。
[OUTPUT]: 验证 Manager 按需读取 Skill，从隔离 Worker 结果选择下一项工作。
[POS]: 保留 Codex app-server 与 CodeBuddy ACP 的集成验证。
[PROTOCOL]: Update this header on change, then check AGENTS.md

Both providers are offline protocol fixtures, proving routing, not model quality.
"""
import json
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread
import time

import pytest

from goodteam_os.project_import import import_project
from goodteam_os.project_terminal import run_terminal, terminal_available
from goodteam_os.project_iteration_execution import iteration_batch_report
from goodteam_os.project_registry import ProjectRegistry
from goodteam_os.task_assistant import TaskAssistantService
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore
from goodteam_os.team_control_plane import ensure_team_state, execute_team_commands, resolve_worker_from_state
from goodteam_os.workers import WorkerJobStore
from test_dispatch_isolation import repository


@pytest.mark.skipif(not terminal_available(), reason="Requires the native macOS project terminal")
def test_read_only_terminal_fetches_http_without_project_write_access(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "reference.txt").write_text("public reference")
    handler = partial(SimpleHTTPRequestHandler, directory=tmp_path)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        serving = Thread(target=server.serve_forever)
        serving.start()
        try:
            cmd = (f"curl -qfsS --max-time 5 http://localhost:{server.server_port}/reference.txt"
                   " && ! touch refused")
            result = run_terminal(project, {"command": cmd}, writable=False, check_current=lambda: None)
        finally:
            server.shutdown()
            serving.join()
    assert result["exit_code"] == 0 and result["stdout"] == "public reference", result
    assert not (project / "refused").exists()


MANAGER_PROTOCOL = r'''
import json, sys
from pathlib import Path

calls = Path(sys.argv[1])
counter = 0
pending = None
thread, turn = "assignment-thread", ""
job_id, batch_run_id = "", ""

def send(value):
    print(json.dumps(value), flush=True)

def tool(name, arguments):
    global pending
    pending = name
    send({"id": "tool:" + name + ":" + turn, "method": "item/tool/call", "params": {
        "threadId": thread, "turnId": turn, "callId": name + ":" + turn,
        "tool": name, "arguments": arguments}})

def reply(text):
    send({"method": "item/agentMessage/delta", "params": {
        "threadId": thread, "turnId": turn, "itemId": "reply", "delta": text}})
    send({"method": "item/completed", "params": {
        "threadId": thread, "turnId": turn,
        "item": {"id": "reply", "type": "agentMessage", "phase": "final_answer", "text": text}}})
    send({"method": "turn/completed", "params": {
        "threadId": thread, "turn": {"id": turn, "status": "completed", "items": []}}})

for line in sys.stdin:
    request = json.loads(line)
    method, params = request.get("method"), request.get("params", {})
    with calls.open("a") as handle:
        handle.write(json.dumps(request) + "\n")
    if method is None:
        receipt = request["result"]
        assert receipt["success"], receipt
        value = json.loads(receipt["contentItems"][0]["text"])
        if pending == "goodteam_personal_skill":
            assert value["entry_id"] and value["trial_id"]
            if counter == 1:
                tool("goodteam_project", {"view": "team"})
            else:
                tool("goodteam_workers", {})
        elif pending == "goodteam_delegate":
            assert value["task_id"] and value["proposal_id"] and value["confirmed"] and value["run_id"]
            if counter == 1:
                reply("已派发研究任务 " + value["task_id"] + "。")
            else:
                reply("受众仍待确认，已派发后续研究任务 " + value["task_id"] + "。")
        elif pending == "goodteam_project":
            assert set(value) == {"team"}
            assert any(row["role"] == "research" and row["capability"] == "ready" for row in value["team"]["roles"])
            tool("goodteam_skill_resource", {"skill_id": methods["file-search"]["skill_id"], "path": "SKILL.md"})
        elif pending == "goodteam_skill_resource" and counter == 1:
            assert value["version_id"] == methods["file-search"]["version_id"] and "rg --files" in value["text"]
            tool("goodteam_delegate", {
                "operation_id": "research-assignment", "role": "research", "execution_policy": "read_only",
                "write_domains": [], "acceptance_criteria": ["Identify the greeting and remaining uncertainty."],
                "delegation": {"purpose": "Explain the product purpose from retained evidence.",
                    "context": "README evidence; unresolved audience question. Locate supporting files. Method " + value["version_id"],
                    "scope": "Read repository only; do not implement."}})
        elif pending == "goodteam_workers":
            assert len(value["workers"]) == 1, value
            worker = value["workers"][0]
            assert worker["role"] == "research" and worker["adapter"] == "codex"
            job_id, batch_run_id = worker["job_id"], worker["batch_run_id"]
            events = worker["native_progress"]["events"]
            assert any(event.get("content") == "Observed greeting in README; checking the audience." for event in events)
            if counter == 2:
                assert worker["native_progress"]["capabilities"]["process_owned"]
                reply("Worker 正在工作；已收到追加要求：结果请标明受众仍待确认。")
            else:
                assert "Observed greeting in README" in json.dumps(worker["worker_output"])
                tool("goodteam_result", {"run_id": batch_run_id})
        elif pending == "goodteam_result":
            assert value["report"]["jobs"][0]["job_id"] == job_id
            assert "Observed greeting in README" in value["worker_results"][0]["summary"]
            assert value["review"]["review_status"] == "missing" and not value["accepted"]
            assert profile["entries"][0]["last_comparison"]["reading"] == "supports"
            summary = value["worker_results"][0]["summary"]
            audience_source = next(line.removeprefix("Audience source: ") for line in summary.splitlines()
                                   if line.startswith("Audience source: "))
            tool("goodteam_skill_resource", {"skill_id": methods["markitdown"]["skill_id"], "path": "SKILL.md"})
        elif pending == "goodteam_skill_resource":
            assert value["version_id"] == methods["markitdown"]["version_id"] and "convert_local" in value["text"]
            tool("goodteam_delegate", {
                "operation_id": "audience-follow-up", "role": "research", "execution_policy": "read_only",
                "write_domains": [], "acceptance_criteria": ["Find clues about the intended audience."],
                "delegation": {"purpose": "Resolve the audience question left open by the first report.",
                    "context": "Read the audience section in " + audience_source + ". Use the available local document reader. Method " + value["version_id"],
                    "scope": "Inspect local docs."}})
        else:
            raise AssertionError(pending)
        continue
    if method == "initialized":
        continue
    if method == "initialize":
        result = {}
    elif method in {"thread/start", "thread/resume"}:
        packet = next(json.loads(line) for line in params["developerInstructions"].splitlines()
                      if line.startswith("{") and '"method_catalog"' in line)
        methods = {item["name"]: item for item in packet["method_catalog"] if item["activation"] == "on_demand"}
        if method == "thread/start":
            names = {item["name"] for item in params["dynamicTools"]}
            assert "goodteam_delegate" in names and "goodteam_advance_authorized_work" not in names
        result = {"thread": {"id": thread, "status": {"type": "idle"}}}
    elif method == "thread/inject_items":
        result = {}
    elif method == "turn/start":
        counter += 1
        turn = "assignment-turn-" + str(counter)
        send({"id": request["id"], "result": {"turn": {"id": turn, "status": "inProgress"}}})
        send({"method": "turn/started", "params": {"threadId": thread, "turn": {"id": turn}}})
        profile = json.loads(next(item["text"].split("\n", 1)[1] for item in params["input"]
                                  if item["text"].startswith("Personal Skill (")))
        if counter == 1:
            assert params["input"][0] == {"type": "text", "text": "这个项目是干嘛的"}
            tool("goodteam_personal_skill", {"action":"notice","quote":"这个项目是干嘛的","situation":"Product discovery",
                "understanding":"Wants audience assumptions investigated.","prediction":"Will ask which audience facts are uncertain."})
        elif counter == 2:
            entry = profile["entries"][0]
            tool("goodteam_personal_skill", {"action":"compare","entry_id":entry["id"],"trial_id":entry["open_trial"]["id"],
                "quote":"受众仍待确认","reading":"supports","reason":"The user explicitly asked to flag the uncertainty."})
        else:
            tool("goodteam_workers", {})
        continue
    else:
        raise AssertionError(method)
    send({"id": request["id"], "result": result})
'''


ACP_PROTOCOL = r'''
import json
import subprocess
import sys

def send(value):
    print(json.dumps({"jsonrpc": "2.0", **value}), flush=True)

def mcp(peer, method, params=None):
    peer.stdin.write(json.dumps({"jsonrpc": "2.0", "id": method,
                                 "method": method, "params": params or {}}) + "\n")
    peer.stdin.flush()
    return json.loads(peer.stdout.readline())["result"]

if "--acp" not in sys.argv:
    if "--version" in sys.argv:
        print("CodeBuddy fixture")
        raise SystemExit
    sys.stdin.read()
    from pathlib import Path
    assert sys.argv[sys.argv.index("--tools") + 1] == "Read,Glob,Grep,WebFetch"
    server = json.loads(sys.argv[sys.argv.index("--mcp-config") + 1])["mcpServers"]["goodteam"]
    with subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as peer:
        receipt = mcp(peer, "tools/call", {"name": "goodteam_terminal", "arguments": {
            "command": "if printf denied > denied.txt; then exit 2; fi; cat original.txt"}})
        result = json.loads(receipt["content"][0]["text"])
        assert result["cwd"] == str(Path.cwd()) and result["stdout"] == "human source\n"
        assert result["exit_code"] == 0 and "Operation not permitted" in result["stderr"]
        peer.stdin.close()
    print(json.dumps([{"type": "result", "subtype": "success", "is_error": False,
                        "result": "Observed terminal output in the isolated read-only workspace."}]))
    raise SystemExit

assert sys.argv[sys.argv.index("--tools") + 1] == "WebFetch"
assert json.loads(sys.argv[sys.argv.index("--settings") + 1])["permissions"]["allow"] == ["WebFetch"]
for line in sys.stdin:
    request = json.loads(line)
    method, params = request["method"], request["params"]
    if method == "initialize":
        assert params["clientCapabilities"] == {}
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True,
                  "promptCapabilities": {"embeddedContext": True}}}
    elif method == "session/new":
        server, = params["mcpServers"]
        assert server["name"] == "goodteam"
        result = {"sessionId": "assignment-acp"}
    elif method == "session/prompt":
        user, context = params["prompt"]
        assert user == {"type": "text", "text": "让 Planner 拆解第一版需求。"}
        assert context["type"] == "resource" and "original.txt" in context["resource"]["text"]
        with subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as peer:
            assert mcp(peer, "initialize")["serverInfo"]["name"] == "goodteam"
            names = {tool["name"] for tool in mcp(peer, "tools/list")["tools"]}
            assert "goodteam_delegate" in names
            if sys.platform == "darwin":
                assert "goodteam_terminal" in names
                terminal = mcp(peer, "tools/call", {"name": "goodteam_terminal", "arguments": {
                    "command": "if printf denied > denied.txt || cat .ENV ../outside.txt; then exit 2; fi; "
                               "git rev-parse --is-inside-work-tree && cat original.txt"}})
                assert terminal["isError"] is False, terminal
                observed = json.loads(terminal["content"][0]["text"])
                assert observed["exit_code"] == 0, observed
                assert observed["stdout"] == "true\nhuman source\n", observed
                assert observed["cwd"].endswith("/source") and observed["stderr"].count("Operation not permitted") == 3
            tool = mcp(peer, "tools/call", {"name": "goodteam_delegate", "arguments": {
                "operation_id": "plan-first-version",
                "role": "planner", "execution_policy": "read_only", "write_domains": [],
                "acceptance_criteria": ["Outline the first set of deliverables."],
                "delegation": {"purpose": "Break down version one.",
                               "context": "The user has settled the first-version goal.",
                               "scope": "Plan the first version."}}})
            assert tool["isError"] is False, tool
            receipt = json.loads(tool["content"][0]["text"])
            assert receipt["confirmed"] and receipt["run_id"]
            peer.stdin.close()
        send({"method": "session/update", "params": {"sessionId": "assignment-acp",
              "update": {"sessionUpdate": "agent_message_chunk",
                         "content": {"type": "text", "text": receipt["task_id"]}}}})
        result = {"stopReason": "end_turn"}
    else:
        raise AssertionError(method)
    send({"id": request["id"], "result": result})
'''


def _wait_for_batch(store, run_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        session = store.read()
        batch = session["project_task_batches"][run_id]
        if batch["status"] == "blocked":
            pytest.fail(f"Batch blocked: {batch.get('error')}")
        if any(item["message_id"].startswith(f"batch-result:{run_id}:") for item in session["timeline"]):
            assert batch["status"] == "review"
            return session
        time.sleep(0.02)
    pytest.fail(f"Batch {run_id} did not publish its result.")


def test_codebuddy_acp_dispatches_first_planner_while_project_is_preparing(tmp_path, monkeypatch, assignment_git):
    from goodteam_os.manager_app_server import close_runtimes

    source = repository(tmp_path / "source")
    workspace = tmp_path / "workspace"
    imported = import_project(workspace, str(source), requested_key="DEMO", default_worker_mode="fake")
    assert imported["readiness"]["project_mode"] == "unconfirmed"
    assert imported["readiness"]["lifecycle"] == "preparing"
    config = Path(imported["project"]["config_path"])
    commands = [{"kind": "change_manager_runtime", "provider": "codebuddy"}]
    if sys.platform == "darwin":
        (source / ".ENV").write_text("isolated test credential")
        (tmp_path / "outside.txt").write_text("outside the project")
        planner = resolve_worker_from_state(ensure_team_state(workspace, "DEMO", config), "planner")
        commands.append({"kind": "change_worker_runtime", "worker_id": planner["worker_id"],
                         "provider": "codebuddy", "model": ""})
    execute_team_commands(workspace, "DEMO", commands, actor="user", surface="team_ui", config_path=config)
    binary = tmp_path / "codebuddy"
    binary.write_text(f"#!{sys.executable}\n" + ACP_PROTOCOL)
    binary.chmod(0o755)
    monkeypatch.setenv("GOODTEAM_CODEBUDDY_PATH", str(binary))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("GOODTEAM_MANAGER_TURN_TIMEOUT_SECONDS", "10")
    service = TaskAssistantService(workspace, project_config=config)
    store = TaskAssistantSessionStore(workspace, "DEMO")
    request = dict(project_key="DEMO", root=source, text="让 Planner 拆解第一版需求。", message_id="acp-assignment")
    try:
        session = service.send_message(**request)["session"]
        receipt = session["manager_app_server"]["requests"]["acp-assignment"]["result"]
        task, = LocalTaskStore(source, "DEMO").list_tasks()
        queued, = session["queued_task_proposals"]
        assert queued["project_task_id"] == receipt["text"] == task["id"]
        assert task["description"] == request["text"] and queued["confirmed"]
        assert receipt["manager_execution"]["adapter"] == "codebuddy-acp"
        assert not session.get("project_continuation") and not session.get("proposed_task")
        settled = _wait_for_batch(store, queued["run_id"])
        batch = settled["project_task_batches"][queued["run_id"]]
        assert settled["manager_app_server"]["tool_receipts"][batch["manager_operation_id"]]["result"]["run_id"] == queued["run_id"]
        job, = WorkerJobStore(source).list_jobs()
        assert job["role"] == "planner"
        if sys.platform == "darwin":
            report = iteration_batch_report(workspace=workspace, project_key="DEMO", root=source, run_id=queued["run_id"])
            assert report["jobs"][0]["adapter"] == "codebuddy"
            assert "isolated read-only workspace" in Path(report["jobs"][0]["result_path"]).read_text()
            assert not (source / "denied.txt").exists()
        assert service.send_message(**request)["session"]["queued_task_proposals"] == settled["queued_task_proposals"]
    finally:
        close_runtimes()


@pytest.fixture
def manager_protocol(tmp_path, monkeypatch):
    from goodteam_os.manager_app_server import ManagerAppServer, close_runtimes

    script, calls = tmp_path / 'manager_protocol.py', tmp_path / 'manager_calls.jsonl'
    script.write_text(MANAGER_PROTOCOL)
    monkeypatch.setenv('GOODTEAM_MANAGER_TURN_TIMEOUT_SECONDS', '10')
    monkeypatch.setattr(ManagerAppServer, '_runtime_config', lambda self: (
        [sys.executable, '-u', str(script), str(calls)], dict(os.environ),
        {'model': 'manager-fixture', 'reasoning_depth': 'high', 'additional_prompt': '', 'provider_connection': None},
        'assignment-fixture'))
    close_runtimes()
    yield calls
    close_runtimes()


@pytest.fixture
def assignment_git(monkeypatch):
    """Inject only this offline fixture's Git; host ownership is unverified here.

    Repository snapshot tests cover production executable admission separately.
    This protocol test retains exact executable identity and real isolated Git
    operations, including on containers whose system UID ownership is remapped.
    """
    if sys.platform == "darwin":
        return  # 使用生产路径解析已安装的 Command Line Tools Git。
    from goodteam_os import dispatch_workspace, repository_snapshot
    from goodteam_os._trusted_system_executable import (
        SYSTEM_EXECUTION_PATH,
        SYSTEM_GIT_CANDIDATES,
        ExecutableIdentity,
    )

    # 按宿主平台选择现有 Git，避免在 macOS 依赖 Xcode 启动器。
    executable = next(path for path, _ in SYSTEM_GIT_CANDIDATES if os.access(path, os.X_OK))
    value = os.stat(executable, follow_symlinks=False)
    identity = ExecutableIdentity(value.st_dev, value.st_ino, value.st_mode)
    def fixture_executable(root, operation):
        return executable, SYSTEM_EXECUTION_PATH, identity
    monkeypatch.setattr(repository_snapshot, '_trusted_git_executable', fixture_executable)
    monkeypatch.setattr(dispatch_workspace, '_trusted_git_executable', fixture_executable)


def test_manager_dispatches_and_picks_follow_up_from_isolated_worker_result(tmp_path, monkeypatch, manager_protocol, assignment_git):
    from docx import Document

    from goodteam_os.personal_skill_host import settings
    settings(tmp_path, {"action": "toggle", "enabled": True, "expected_revision": 0})
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'README.md').write_text('Hello from the project. The intended audience is not specified.\n')
    (source / '.env').write_text('GOODTEAM_FIXTURE_SECRET=local-only\n')
    (source / 'materials').mkdir()
    brief = Document()
    brief.add_heading('Audience', level=1)
    brief.add_paragraph('First-time maintainers')
    brief.save(source / 'materials' / 'audience.docx')
    monkeypatch.setattr('goodteam_os.workers.default_embedder', lambda: None)
    config = tmp_path / 'projects/demo.local.yaml'
    config.parent.mkdir()
    config.write_text(f'key: DEMO\nsource_type: existing_project\nrepos:\n  root: {source}\nworker_backend:\n  mode: codex\n'
                      'worker_type_settings:\n  research:\n    desired_instances: 2\n')
    ProjectRegistry().register_project(config, root=source, key='DEMO')
    binary_dir = tmp_path / 'bin'
    binary_dir.mkdir()
    binary = binary_dir / 'codex'
    release = tmp_path / 'release_worker'
    binary.write_text(f'#!{sys.executable}\n' + '''import json, os, sys, time
from pathlib import Path
if '--version' in sys.argv:
    print('assignment protocol fixture')
    raise SystemExit()
prompt = sys.stdin.read()
assert 'RESEARCH_ROLE_RUNTIME' in prompt
if 'Find clues about the intended audience.' in prompt:
    from docx import Document
    assert 'Resolve the audience question left open by the first report.' in prompt
    assert 'materials/audience.docx' in prompt and 'Method version-' in prompt
    report = 'materials/audience.docx, Audience: ' + Document('materials/audience.docx').paragraphs[1].text
else:
    assert '这个项目是干嘛的' in prompt
    assert 'Explain the product purpose from retained evidence.' in prompt
    assert 'README evidence; unresolved audience question.' in prompt
    assert 'Read repository only; do not implement.' in prompt
    assert 'Identify the greeting and remaining uncertainty.' in prompt
    assert 'Locate supporting files. Method version-' in prompt
    source_file, = Path('materials').glob('*.docx')
    report = 'Observed greeting in README. Remaining: independent review.\\nAudience source: ' + source_file.as_posix()
assert sys.argv[sys.argv.index('--model') + 1] == 'research-role-fixture'
assert Path('README.md').read_text() == 'Hello from the project. The intended audience is not specified.\\n'
assert 'sandbox_mode="read-only"' in sys.argv
profile = next(arg.split('"')[1] for arg in sys.argv if arg.startswith('default_permissions='))
assert f'permissions.{profile}.extends=":read-only"' in sys.argv
assert f'permissions.{profile}.network.enabled=true' in sys.argv
assert not Path('.git').exists() and not Path('.env').exists()
assert '"source_git_state": "non_git"' in prompt
print(json.dumps({'type': 'item.completed', 'item': {'id': 'progress', 'type': 'agent_message',
    'text': 'Observed greeting in README; checking the audience.'}}), flush=True)
deadline = time.monotonic() + 15
while not Path(os.environ['ASSIGNMENT_RELEASE']).exists():
    assert time.monotonic() < deadline, 'Worker was not released by the test'
    time.sleep(0.02)
Path(sys.argv[sys.argv.index('--output-last-message') + 1]).write_text(report + '\\n')
print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'cached_input_tokens': 0, 'output_tokens': 5}}), flush=True)
''')
    binary.chmod(0o755)
    monkeypatch.setenv('PATH', str(binary_dir) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('ASSIGNMENT_RELEASE', str(release))
    team = ensure_team_state(tmp_path, 'DEMO', config)
    assert resolve_worker_from_state(team, 'research')['worker_id'] == 'research-a'
    execute_team_commands(tmp_path, 'DEMO', [
        {'kind': 'change_worker_runtime', 'worker_id': 'research-a', 'model': 'research-role-fixture',
         'additional_prompt': 'RESEARCH_ROLE_RUNTIME'},
    ], actor='user', surface='team_ui', config_path=config)
    service = TaskAssistantService(tmp_path, project_config=config)
    # This fixture exercises native orchestration from an already-ready project.
    monkeypatch.setattr(service, '_readiness_state', lambda *_: {'project_mode': 'existing_project', 'lifecycle': 'ready'})
    monkeypatch.setattr(service, 'session', lambda *_, **__: TaskAssistantSessionStore(tmp_path, 'DEMO').read())
    request = dict(project_key='DEMO', root=source, text='这个项目是干嘛的', message_id='research')
    from goodteam_os import dispatch

    created_jobs = []
    create = dispatch._create_track_job
    def observe_creation(*args, **kwargs):
        actual = create(*args, **kwargs)
        assert actual['role'] == 'research' and actual['id'] != actual['worker_id']
        assert actual['model'] == 'research-role-fixture' and actual['additional_prompt'] == 'RESEARCH_ROLE_RUNTIME'
        persisted = next(item for item in WorkerJobStore(source).list_jobs() if item['id'] == actual['id'])
        assert persisted['worker_id'] == actual['worker_id']
        created_jobs.append(actual['id'])
        return actual
    monkeypatch.setattr(dispatch, '_create_track_job', observe_creation)
    store = TaskAssistantSessionStore(tmp_path, 'DEMO')
    try:
        session = service.send_message(**request)['session']
        queued, = session['queued_task_proposals']
        assert not session['proposed_task'] and not session.get('project_continuation')
        assert queued['confirmed'] and queued['run_id']
        task, = LocalTaskStore(source, 'DEMO').list_tasks()
        assert task['id'] == queued['project_task_id']
        assert task['role'] == 'research' and task['execution_policy'] == 'read_only'
        assert 'worker_id' not in task and 'worker_id' not in queued['assignment']
        assert task['description'] == queued['exact_request'] == request['text']
        assert task['delegation']['source_messages'] == [{'message_id': 'research', 'content': request['text']}]
        calls = manager_protocol.read_bytes()
        service.send_message(**request)
        assert manager_protocol.read_bytes() == calls
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            jobs = WorkerJobStore(source).list_jobs()
            if jobs and WorkerJobStore(source).native_events(jobs[0]['id'])['events']:
                break
            time.sleep(0.02)
        else:
            pytest.fail('Native Worker progress did not arrive while the batch was running.')
        additional = service.send_message(project_key='DEMO', root=source,
            text='结果请标明受众仍待确认。', message_id='additional')
        assert additional['session']['assistant_requests']['additional']['status'] == 'succeeded'
    finally:
        release.touch()
    settled = _wait_for_batch(store, queued['run_id'])
    report = iteration_batch_report(workspace=tmp_path, project_key='DEMO', root=source, run_id=queued['run_id'])
    job, = report['jobs']
    assert job['role'] == 'research' and job['write_scope_verified']
    assert report['baseline']['source_git_state'] == 'non_git'
    assert report['integration'] == {'status': 'not_applicable', 'reason': 'read_only_directory_snapshot'}
    assert created_jobs == [job['job_id']]
    persisted = WorkerJobStore(source).list_jobs()[0]
    # The immutable task intent protects the same delegated context on replay.
    from goodteam_os.tasks import project_task_intent
    assert project_task_intent(task)['delegation'] == task['delegation']
    assert persisted['role'] == 'research'
    timeline = settled['timeline']
    replies = [item for item in timeline if item['message_id'].startswith('batch-result:')]
    assert len(replies) == 1
    assert 'Observed greeting in README' in replies[0]['content']
    assert 'independent review' in replies[0]['content']
    returned = replies[0]['details']['source_evidence']['worker_results'][0]
    assert returned['job_id'] == job['job_id'] and 'worker_id' not in returned
    assert LocalTaskStore(source, 'DEMO').get_task(task['id'])['status'] == 'review'
    checked = service.send_message(project_key='DEMO', root=source,
        text='请检查真实成果并说明下一步。', message_id='check-result')['session']
    assert checked['assistant_requests']['check-result']['status'] == 'succeeded'
    assert any('已派发后续研究任务' in item.get('content', '') for item in checked['timeline'])
    first, follow_up = checked['queued_task_proposals']
    assert first['run_id'] != follow_up['run_id'] and follow_up['confirmed']
    final = _wait_for_batch(store, follow_up['run_id'])
    assert any('materials/audience.docx, Audience: First-time maintainers' in item['content']
               for item in final['timeline'] if item['message_id'].startswith('batch-result:'))
    requests = [json.loads(line) for line in manager_protocol.read_text().splitlines()]
    assert [item['method'] for item in requests if item.get('method') in {'thread/start', 'thread/resume'}] == [
        'thread/start', 'thread/resume', 'thread/resume']
    assert len([item for item in requests if item.get('method') == 'turn/start']) == 3
    assert len(WorkerJobStore(source).list_jobs()) == len(created_jobs) == 2
    assert not (source / '.git').exists() and (source / '.env').is_file()


def test_duckdb_discrepancy_guides_a_second_isolated_assignment(tmp_path, monkeypatch, assignment_git):
    """Fixture Manager choices and CLI protocol, with real SQL in both Worker snapshots."""
    pytest.importorskip("duckdb", reason="Install the duckdb-analysis Skill requirements to run this smoke")
    from types import SimpleNamespace
    from goodteam_os.manager_tools import ManagerTools
    from goodteam_os.projects import write_project_config

    source = tmp_path / "source"
    source.mkdir()
    (source / "orders.csv").write_text("order_id,expected_cents\nA,700\nB,300\n")
    (source / "payments.csv").write_text("order_id,payment_id,cents\nA,TX1,700\nA,TX1,700\nB,TX2,300\n")
    config = write_project_config(tmp_path / "projects", "DEMO", "Demo", repo_path=str(source), worker_mode="codex")
    ProjectRegistry().register_project(config, root=source, key="DEMO")
    store = TaskAssistantSessionStore(tmp_path, "DEMO")
    request = "Reconcile the two CSVs and investigate any overpayment."
    store.append_message("reconcile", "user", request)
    runtime = SimpleNamespace(store=store, workspace=tmp_path, root=source, key="DEMO", config=config)
    manager = ManagerTools(runtime, logical_id="reconcile", background=False)
    prompt = manager.instructions(text=request, context={})
    catalog = next(json.loads(line)["method_catalog"] for line in prompt.splitlines()
                   if line.startswith("{") and '"method_catalog"' in line)
    method = next(item for item in catalog if item["name"] == "duckdb-analysis")
    call = partial(manager.call, logical_ids=["reconcile"])
    skill = call("goodteam_skill_resource", {"skill_id": method["skill_id"], "path": "SKILL.md"}, call_id="method")

    # The offline CLI runs only the query passed in this assignment and returns its reproducible evidence.
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n" + r"""
import json, re, sys
from pathlib import Path
if "--version" in sys.argv:
    print("DuckDB Worker fixture")
    raise SystemExit
import duckdb
prompt = sys.stdin.read()
assert 'sandbox_mode="read-only"' in sys.argv
query = json.loads(re.search(r"<query>(.*?)</query>", prompt).group(1))
with duckdb.connect() as db:
    rows = db.execute(query["sql"], query["parameters"]).fetchall()
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps({**query, "rows": rows}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 0, "output_tokens": 0}}))
""")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    def run_query(purpose, sql, parameters):
        context = json.dumps({"sql": sql, "parameters": parameters})
        receipt = call("goodteam_delegate", {"operation_id": purpose, "role": "research", "execution_policy": "read_only",
            "write_domains": [], "acceptance_criteria": ["Report the rows, SQL and bound parameters."],
            "delegation": {"purpose": purpose, "scope": "Read the supplied CSVs.",
                           "context": f"{skill['text']}\n<query>{context}</query>"}}, call_id=purpose)
        _wait_for_batch(store, receipt["run_id"])
        result = call("goodteam_result", {"run_id": receipt["run_id"]}, call_id="read-" + purpose)
        job, = result["report"]["jobs"]
        assert job["write_scope_verified"] and not result["accepted"]
        evidence, = result["worker_results"]
        assert evidence["job_id"] == job["job_id"]
        observed = json.loads(evidence["summary"])
        assert (observed["sql"], observed["parameters"]) == (sql, parameters)
        return observed["rows"]

    differences = run_query("Reconcile payment totals",
        "WITH totals AS (SELECT order_id, sum(cents) paid FROM 'payments.csv' GROUP BY order_id) "
        "SELECT order_id, coalesce(paid, 0) - coalesce(expected_cents, 0) delta FROM 'orders.csv' "
        "FULL JOIN totals USING (order_id) WHERE delta != 0 ORDER BY order_id", [])
    assert differences == [["A", 700]]
    overpaid = [key for key, delta in differences if delta > 0]
    duplicates = run_query("Investigate repeated transactions for overpaid orders",
        "SELECT order_id, payment_id, count(*) FROM 'payments.csv' WHERE order_id IN (SELECT unnest(?)) "
        "GROUP BY order_id, payment_id HAVING count(*) > 1 ORDER BY order_id, payment_id", [overpaid])
    assert duplicates == [["A", "TX1", 2]]
    assert len({proposal["run_id"] for proposal in store.read()["queued_task_proposals"]}) == 2
