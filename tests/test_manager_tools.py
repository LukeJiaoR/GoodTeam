"""[INPUT]: Manager 工具、任务账与项目会话。
[OUTPUT]: 委派校验、受阻通知、重放与控制额度回归。
[POS]: 验证原始任务与验收标准进入既有队列。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from concurrent.futures import ThreadPoolExecutor
import subprocess
from types import SimpleNamespace

import pytest

from goodteam_os.assistant_requests import update_request
from goodteam_os.manager_tools import ManagerTools
from goodteam_os.project_import import import_project
from goodteam_os.projects import write_project_config
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.team_control_plane import ensure_team_state
from goodteam_os.tasks import LocalTaskStore
from test_dispatch_isolation import repository


def _tools(tmp_path, monkeypatch, *, git_ready=True):
    monkeypatch.setattr("goodteam_os.project_iteration_execution._execute_batch", lambda **_: None)
    root = tmp_path / "repo"
    if git_ready:
        repository(root)
    else:
        root.mkdir()
    config = write_project_config(tmp_path / "projects", "DEMO", "Demo", repo_path=str(root), worker_mode="fake")
    ensure_team_state(tmp_path, "DEMO", config)
    store = TaskAssistantSessionStore(tmp_path, "DEMO")
    store.append_message("request", "user", "Research the repository and cite the current implementation.")
    update_request(store, "request", attempt=1, status="running", phase="model")
    runtime = SimpleNamespace(store=store, workspace=tmp_path, root=root, key="DEMO", config=config)
    return ManagerTools(runtime, logical_id="request", background=False), store, root


@pytest.mark.parametrize("instruction", ["请帮我初始化 Git。", "你来进行初始化吧"])
def test_manager_initializes_an_empty_project_from_a_current_user_instruction(tmp_path, instruction):
    root, workspace = tmp_path / "source", tmp_path / "workspace"
    root.mkdir()
    project = import_project(workspace, str(root), requested_key="DEMO", display_name="Demo")["project"]
    store = TaskAssistantSessionStore(workspace, "DEMO")
    runtime = SimpleNamespace(store=store, workspace=workspace, root=root, key="DEMO", config=project["config_path"])
    args = {"operation_id": "git-setup"}
    tools = ManagerTools(runtime, logical_id="preview", background=False)

    def call(message_id, text, logical_ids):
        store.append_message(message_id, "user", text)
        update_request(store, message_id, attempt=1, status="running", phase="model")
        return tools.call("goodteam_init_git", args, call_id=message_id, logical_ids=logical_ids)

    preview = call("preview", "如何在这个项目初始化 Git？先告诉我会生成哪些文件。", ["preview"])
    assert preview["status"] == "preview" and "confirmation_command" not in preview
    assert list(root.iterdir()) == []
    store.append_message("offer-topic", "user", "用终端检查当前目录和 Git 状态。")
    store.append_event("reply:offer-topic", "conversation_replied", details={"native_manager": True},
                       content="我可以帮你初始化一个本地 Git 基线（`README.md` 和 `.gitignore`）。")
    active_inputs = ["offer-topic", "approve"]
    result = call("approve", instruction, active_inputs)
    assert result["status"] == "initialized" and result["remote_created"] is False
    assert result["authorization_message_id"] == "approve"
    assert tools.call("goodteam_init_git", args, call_id="replay", logical_ids=active_inputs) == result
    tracked = subprocess.check_output(["git", "-C", str(root), "ls-tree", "--name-only", "HEAD"], text=True).splitlines()
    assert set(tracked) == set(preview["initial_files"]) == {"README.md", ".gitignore"}
    assert all((root / name).read_text() == text for name, text in preview["initial_files"].items())
    assert not subprocess.check_output(["git", "-C", str(root), "remote"], text=True)
    assert not store.read().get("project_task_batches") and not LocalTaskStore(root, "DEMO").list_tasks()


def test_manager_posts_a_recovery_step_when_git_prevents_worker_start(tmp_path, monkeypatch):
    tools, store, root = _tools(tmp_path, monkeypatch, git_ready=False)
    args = {"operation_id": "write", "role": "implementation", "execution_policy": "workspace_write",
            "write_domains": ["README.md"], "acceptance_criteria": ["Describe the project."],
            "delegation": {"purpose": "Write the README", "context": "New directory", "scope": "README only"}}
    with pytest.raises(ValueError, match="concrete project-relative paths"):
        tools.call("goodteam_delegate", {**args, "write_domains": ["."]}, call_id="invalid", logical_ids=["request"])
    assert not LocalTaskStore(root, "DEMO").list_tasks()
    assert not store.read().get("manager_app_server", {}).get("tool_receipts")
    for call_id in ("original", "replayed"):
        with pytest.raises(ValueError, match="require an initial Git commit"):
            tools.call("goodteam_delegate", args, call_id=call_id, logical_ids=["request"])
    session = store.read()
    notice, = [event for event in session["timeline"] if event.get("event") == "conversation_replied"]
    task, = LocalTaskStore(root, "DEMO").list_tasks()
    assert task["id"] == notice["details"]["task_id"] and task["status"] == "todo"
    assert "did not start" in notice["content"] and "Git baseline and recovery" in notice["content"]
    assert not session.get("project_task_batches")


def test_multi_message_delegation_binds_the_visible_human_sources(tmp_path, monkeypatch):
    tools, store, root = _tools(tmp_path, monkeypatch)
    store.append_event("boundary", "task_confirmed")
    store.append_message("scope", "user", "First cover the offline workflow.")
    store.append_message("import", "user", "External issue context.")
    store._mutate(lambda session: {**session, "external_inputs": {"import": {"kind": "source_update"}}})
    store.append_message("assign", "user", "Ask the PM to document that workflow.")
    store.append_message("later", "user", "This belongs to the next turn.")
    turn = ["scope", "assign"]
    intake = tools.call("goodteam_project", {"view": "intake"}, call_id="sources", logical_ids=turn)
    assert intake["current_message_ids"] == [row["message_id"] for row in intake["user_messages"]] == turn
    args = {"operation_id": "document", "role": "product_requirement", "execution_policy": "read_only",
            "write_domains": [], "acceptance_criteria": ["Identify the offline requirement."],
            "delegation": {"purpose": "Define requirements", "context": "Offline workflow", "scope": "Requirements only"}}
    with pytest.raises(ValueError, match="multi-message"):
        tools.call("goodteam_delegate", args, call_id="ambiguous", logical_ids=turn)
    with pytest.raises(ValueError, match="intake view"):
        tools.call("goodteam_delegate", {**args, "operation_id": "invalid", "source_message_ids": ["import", "assign"]},
                   call_id="invalid", logical_ids=turn)
    receipt = tools.call("goodteam_delegate", {**args, "source_message_ids": turn}, call_id="assign", logical_ids=turn)
    assert receipt["confirmed"] and receipt["run_id"]
    task, = LocalTaskStore(root, "DEMO").list_tasks()
    assert task["delegation"]["source_messages"] == intake["user_messages"]


def test_concurrent_tool_delivery_reuses_one_original_assignment(tmp_path, monkeypatch):
    from goodteam_os import project_iteration_execution

    tools, store, root = _tools(tmp_path, monkeypatch)
    criterion = "Verify each source reference against the retained project files. " * 70 + "Record omissions."
    args = {"operation_id": "research", "role": "research", "source_message_ids": ["request"],
            "execution_policy": "read_only", "write_domains": [], "acceptance_criteria": [criterion],
            "delegation": {"purpose": "Understand the project", "context": "Current repository", "scope": "Read only"}}
    with pytest.raises(ValueError, match="Provide 1 to 8 nonempty acceptance criteria"):
        tools.call("goodteam_delegate", {**args, "acceptance_criteria": ["Verify one item."] * 9},
                   call_id="invalid-criteria", logical_ids=["request"])
    assert not LocalTaskStore(root, "DEMO").list_tasks()
    assert not store.read().get("manager_app_server", {}).get("tool_receipts")
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(tools.call, "goodteam_delegate", args, call_id=str(index), logical_ids=["request"])
                 for index in range(2)]
        results = [call.result(timeout=5) for call in calls]
    assert results[0] == results[1]
    assert results[0]["status"] == "claimed"
    def project(view):
        return tools.call("goodteam_project", {"view": view}, call_id="inspect", logical_ids=["request"])
    assert project("tasks")["backlog"]["candidates"][0]["acceptance_criteria"] == [criterion]
    assert project("queue")["queue"][0]["assignment"]["acceptance_criteria"] == [criterion]
    assert len(LocalTaskStore(root, "DEMO").list_tasks()) == len(store.read()["queued_task_proposals"]) == 1
    # An interruption after admission reuses the original assignment and batch.
    receipt_key = next(iter(store.read()["manager_app_server"]["tool_receipts"]))
    def after_confirmation(session):
        session["manager_app_server"]["tool_receipts"][receipt_key]["status"] = "started"
        return session
    store._mutate(after_confirmation)
    recovered = tools.call("goodteam_delegate", args, call_id="recovery", logical_ids=["request"])
    assert recovered["run_id"] == results[0]["run_id"] and recovered["confirmed"]
    assert len(store.read()["project_task_batches"]) == 1

    run_batch = project_iteration_execution.run_queued_iteration_batch
    def stop_before_admission(**inputs):
        update_request(store, "request", stop_requested=True)
        return run_batch(**inputs)
    monkeypatch.setattr(project_iteration_execution, "run_queued_iteration_batch", stop_before_admission)
    with pytest.raises(ValueError, match="stopped before batch admission"):
        tools.call("goodteam_delegate", {**args, "operation_id": "stop-race"}, call_id="late", logical_ids=["request"])
    assert len(store.read()["project_task_batches"]) == 1


def test_concurrent_controls_share_original_followup_allowance(tmp_path, monkeypatch):
    from goodteam_os import task_assistant, manager_worker_control

    from goodteam_os.workers import WorkerJobStore
    tools, store, _root = _tools(tmp_path, monkeypatch)
    rows = [{"job_id": name, "batch_run_id": "batch", "run_id": "dispatch", "adapter": "pi"}
            for name in ("job-one", "job-two")]
    monkeypatch.setattr(task_assistant, "worker_invocation_context", lambda *_a, **_k: {"current": rows})
    monkeypatch.setattr(manager_worker_control, "_target", lambda *_a, **_k: rows[0])
    sent = []
    def enqueue(_self, job_id, action, **kwargs):
        assert kwargs["actor"] == "manager" and kwargs["wait_for_ack"] is False
        sent.append(job_id)
        return {"control_state": "queued", "accepted": False}
    monkeypatch.setattr(WorkerJobStore, "session_control", enqueue)
    store._mutate(lambda session: {**session,
        "project_continuation": {"id": "grant", "status": "active", "discovery": {"worker_follow_up_limit": 1}},
        "project_task_batches": {"batch": {"expected_continuation_id": "grant"}}})
    with pytest.raises(ValueError, match="declared operation"):
        tools.call("goodteam_worker_control", {"operation_id": "outside-schema", "job_id": "job-one",
            "action": "steer", "message": "This must not bypass the follow-up allowance."},
            call_id="outside-schema", logical_ids=["request"])
    assert not sent and not store.read()["project_continuation"].get("manager_native_controls")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(tools.call, "goodteam_worker_control",
            {"operation_id": row["job_id"], "job_id": row["job_id"], "action": "follow_up", "message": "Report current progress."},
            call_id=row["job_id"], logical_ids=["request"]) for row in rows]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(future.result(timeout=5))
            except ValueError as exc:
                outcomes.append(str(exc))
    assert len(sent) == 1
    assert len(store.read()["project_continuation"]["manager_native_controls"]) == 1
    assert any(isinstance(item, str) and "allowance" in item for item in outcomes)
