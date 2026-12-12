"""Resume a read-only dispatch blocked by the old Git requirement."""

from types import SimpleNamespace
import pytest

from goodteam_os import web
from goodteam_os.assistant_queue import project_task_proposal
from goodteam_os.manager_tools import ManagerTools
from goodteam_os.memory_storage import MemoryStorageError
from goodteam_os.project_import import import_project
from goodteam_os.project_iteration_execution import run_queued_iteration_batch
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore
from goodteam_os.workers import WorkerJobStore


def test_empty_project_resumes_the_original_read_only_batch_without_git(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    workspace, root = tmp_path / "workspace", tmp_path / "stockflow"
    root.mkdir()
    project = import_project(workspace, str(root), default_worker_mode="fake")["project"]
    key = project["project_key"]
    home = web.build_project_home(workspace, key)
    assert home["readiness"]["project_mode"] == "unconfirmed"
    assert home["git_baseline"]["scaffold_available"] is True
    assert list(root.iterdir()) == []
    text = "规划第一次迭代。"
    task = LocalTaskStore(root, key).create_task(title=text, description=text,
                                                role="planner", execution_policy="read_only")
    queued = project_task_proposal(task, proposal_id="first-plan", text=text,
                                   source="project_request", source_message_ids=["first-plan"])
    request = {"proposal_ids": [queued["id"]], "expected_revisions": {queued["id"]: queued["revision"]},
               "confirmed": True}
    store = TaskAssistantSessionStore(workspace, key)
    store._mutate(lambda session: {**session, "queued_task_proposals": [queued]})

    # Retain a real pre-fix failure so Work and the Manager can explain it on read.
    batch_inputs = dict(workspace=workspace, project_key=key, root=root, project_config=project["config_path"], **request)
    with monkeypatch.context() as patch:
        patch.setattr("goodteam_os.dispatch_workspace.inspect_repository_git", lambda *_, **__: {"state": "valid_head"})
        with pytest.raises(ValueError, match="not a git repository"):
            run_queued_iteration_batch(**batch_inputs)
    run_id, = store.read()["project_task_batches"]
    work = web.build_project_work_state(workspace, key)
    notice, = [item for item in work["project_assistant"]["timeline"] if item["id"].startswith("batch-result:")]
    assert queued["project_task_id"] in notice["content"] and "目录快照" in notice["content"]
    batch = work["task_assistant_session"]["project_task_batches"][run_id]
    assert batch["status"] == "blocked" and batch["recovery"]["retryable_task_ids"] == []

    # The original result was visible while the model was still composing its reply.
    def bind_older_delegation(session):
        session["project_task_batches"][run_id]["manager_operation_id"] = "dispatch-operation"
        session["manager_app_server"] = {"tool_receipts": {"dispatch-operation": {
            "tool": "goodteam_delegate", "status": "completed", "logical_ids": ["first-plan"],
            "result": {"run_id": run_id, "status": "running"},
        }}}
        return session

    store._mutate(bind_older_delegation)
    store.append_event("manager-tool:dispatch-operation", "manager_task_delegated")
    store.append_event("reply:first-plan", "conversation_replied", content="已派发，正在执行。",
                       details={"native_manager": True})
    original = store.read()
    assert original["timeline"][-1]["message_id"] == "reply:first-plan"
    work = web.build_project_work_state(workspace, key)
    reply, displayed_result = work["project_assistant"]["timeline"][-2:]
    assert reply["id"] == "reply:first-plan" and "实际执行状态见下方批次结果" in reply["content"]
    assert displayed_result == notice
    assert not any(item["event"] == "manager_task_delegated"
                   for item in work["project_assistant"]["timeline"] if item.get("event"))

    runtime = SimpleNamespace(store=store, workspace=workspace, key=key, root=root)
    observation = ManagerTools(runtime, logical_id="inspection", background=False).call(
        "goodteam_result", {"run_id": run_id}, call_id="read-batch", logical_ids=["inspection"])
    assert observation["status"] == "blocked" and observation["report"] is None
    assert "directory snapshot" in observation["next_step"]
    assert store.read()["timeline"] == original["timeline"]

    result = run_queued_iteration_batch(**batch_inputs)
    assert result["status"] == "review" and result["run_id"] == run_id
    job, = result["report"]["jobs"]
    assert job["project_task_id"] == queued["project_task_id"] and job["outcome"] == "ok"
    assert job["baseline_snapshot_id"] == job["result_snapshot_id"] and job["write_scope_verified"]
    assert not (root / ".git").exists() and len(WorkerJobStore(root).list_jobs()) == 1

    ledger = LocalTaskStore(root, key)
    reviewed_task = ledger.get_task(queued["project_task_id"])
    reviewed_batch = store.read()["project_task_batches"][run_id]

    def unavailable_timeline(*args, **kwargs):
        raise OSError("timeline temporarily unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(TaskAssistantSessionStore, "append_event", unavailable_timeline)
        with pytest.raises(MemoryStorageError, match="memory_storage_unavailable"):
            run_queued_iteration_batch(**batch_inputs)
    assert ledger.get_task(queued["project_task_id"]) == reviewed_task
    assert store.read()["project_task_batches"][run_id] == reviewed_batch

    (root / ".DS_Store").write_bytes(b"ignored Finder metadata")
    recovered = web.initialize_project_git_for_request(workspace, {"project_key": key, "scaffold_new_project": True})
    assert recovered["state"] == "valid_head" and recovered["remote_created"] is False
    assert (root / "README.md").is_file() and (root / ".gitignore").is_file()
    assert run_queued_iteration_batch(**batch_inputs)["report"] == result["report"]
    assert ledger.get_task(queued["project_task_id"]) == reviewed_task
    (root / "business.txt").write_text("Do not scaffold an existing project")
    with pytest.raises(ValueError, match="empty imported project"):
        web.initialize_project_git_for_request(workspace, {"project_key": key, "scaffold_new_project": True})
