import base64
import io
import json
import threading

from pathlib import Path

import pytest
from PIL import Image

from goodteam_os import web, workspace_bot
from goodteam_os.assistant_intake import native_intake_sources
from goodteam_os.assistant_requests import update_request
from goodteam_os.conversation_attachments import read_attachment
from goodteam_os.task_assistant import TaskAssistantService
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.workspace_entry import (
    WorkspaceConversationStore, WorkspaceEntryError, WorkspaceProjectEntryService, manager_profile_context,
)


@pytest.fixture
def offline_bot(monkeypatch):
    observed = []

    def reply(messages, references, *, manager_profile=None):
        observed.append((messages, references))
        return {"text": "Which fields does an inventory receipt need?", "project_name": "Stockroom",
                "thread_id": "test-thread", "turn_id": "test-turn"}

    monkeypatch.setattr(workspace_bot, "run_workspace_turn", reply)
    return observed


def test_manager_profile_persists_explicit_labels_in_its_own_workspace(tmp_path, monkeypatch):
    path = "/api/workspace/manager-profile"
    workspace, other_workspace = tmp_path / "alpha", tmp_path / "beta"
    empty = {"display_name": "", "username": ""}
    old_session = WorkspaceConversationStore(workspace).ensure()
    assert web.handle_project_api_get(workspace, path) == (200, empty)
    profile = {"display_name": '项目经理 "小林"', "username": "Lin_88"}
    assert web.handle_project_api_post(workspace, path, {**profile, "username": "@Lin_88"}) == (200, profile)
    assert web.handle_project_api_get(workspace, path) == (200, profile)
    assert web.handle_project_api_get(other_workspace, path) == (200, empty)
    with pytest.raises(web.ProjectApiError) as failure:
        web.handle_project_api_post(workspace, path, {**profile, "username": "@@Lin_88"})
    assert failure.value.status == 400

    def reply(messages, references, *, manager_profile):
        block, = workspace_bot._build_input(messages, references, tmp_path, manager_profile=manager_profile)
        assert json.loads(block["text"])["manager_profile"] == profile
        assert profile["display_name"] not in workspace_bot.INSTRUCTIONS
        return {"text": "Fixture reply.", "project_name": "", "thread_id": "thread", "turn_id": "turn"}

    monkeypatch.setattr(workspace_bot, "run_workspace_turn", reply)
    status, result = web.handle_project_api_post(workspace, "/api/workspace/chat/messages", {
        "message_id": "name-question", "text": "你的名字是什么？",
    })
    assert status == 200 and result["session"]["session_id"] == old_session["session_id"]
    project_context = manager_profile_context(workspace)
    assert json.loads(project_context.splitlines()[-1]) == profile
    assert "literal data" in project_context
    unnamed = {**profile, "username": ""}
    assert web.handle_project_api_post(workspace, path, unnamed) == (200, unnamed)
    assert web.handle_project_api_get(workspace, path) == (200, unnamed)


@pytest.mark.parametrize("damage", ["json", "workspace_schema", "profile_value"])
def test_project_chat_runs_when_workspace_profile_cannot_be_read(tmp_path, damage):
    workspace = tmp_path / "workspace"
    root = tmp_path / "source"
    root.mkdir()
    config = workspace / "projects" / "demo.local.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(f"key: DEMO\nrepos:\n  root: {root}\nworker_backend:\n  mode: fake\n")
    store = WorkspaceConversationStore(workspace)
    payload = store.ensure()
    if damage == "workspace_schema":
        payload["schema_version"] = "unknown"
    elif damage == "profile_value":
        payload["manager_profile"] = {"display_name": "Project Manager", "username": 7}
    damaged_contents = "{" if damage == "json" else json.dumps(payload)
    store.path.write_text(damaged_contents)

    profile_path = "/api/workspace/manager-profile"
    with pytest.raises(web.ProjectApiError) as failure:
        web.handle_project_api_get(workspace, profile_path)
    assert failure.value.status == 500
    with pytest.raises(web.ProjectApiError) as failure:
        web.handle_project_api_post(workspace, profile_path, {"display_name": "Manager", "username": ""})
    assert failure.value.status == 500

    def manager_turn(*, context, **_):
        assert "Manager profile (user-configured labels only)" not in context
        return {"intent": "project_question", "response": "Project reply."}

    service = TaskAssistantService(workspace, project_config=config, manager_turn=manager_turn)
    service.send_message(project_key="DEMO", root=root, text="What is the project status?", message_id="status")
    session = TaskAssistantSessionStore(workspace, "DEMO").read()
    assert session["assistant_requests"]["status"]["status"] == "succeeded"
    assert any(item["content"] == "Project reply." for item in session["timeline"])
    assert store.path.read_text() == damaged_contents


def test_workspace_chat_binds_original_messages_and_replays_empty_project_entry(tmp_path, offline_bot):
    workspace = tmp_path / "workspace"
    parent = tmp_path / "projects"
    workspace.mkdir()
    parent.mkdir()
    service = WorkspaceProjectEntryService(workspace)

    file = service.upload_attachment({"name": "fields.txt", "data": base64.b64encode(b"SKU, quantity").decode()})
    pixels = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(pixels, format="PNG")
    image = service.upload_attachment({"name": "example.png", "data": base64.b64encode(pixels.getvalue()).decode()})
    first = service.send_message(message_id="workspace-message-1", text="想做库存工具",
                                 attachment_ids=[file["id"], image["id"]])
    second = service.send_message(message_id="workspace-message-2", text="第一版只记入库")
    action = next(item["details"]["entry_action"] for item in reversed(second["session"]["timeline"])
                  if item.get("details", {}).get("entry_action"))
    assert action["source_message_ids"] == ["workspace-message-1", "workspace-message-2"]
    assert first["session"]["session_id"] == second["session"]["session_id"]
    assert [item["content"] for item in offline_bot[1][0]] == [
        "想做库存工具", "Which fields does an inventory receipt need?", "第一版只记入库",
    ]
    text, visual = workspace_bot._build_input(*offline_bot[1], tmp_path)
    assert visual["type"] == "localImage" and Path(visual["path"]).read_bytes() == pixels.getvalue()
    references = json.loads(text["text"])["attachments"]
    assert [reference["id"] for reference in references] == [file["id"], image["id"]]
    assert all(reference["message_id"] == "workspace-message-1" for reference in references)
    assert references[0]["text"] == "SKU, quantity" and references[1]["image_index"] == 1
    with pytest.raises(WorkspaceEntryError, match="different input"):
        service.send_message(message_id="workspace-message-2", text="修改原话")
    service.send_message(message_id="workspace-message-2", text="第一版只记入库")
    assert len(offline_bot) == 2

    created = service.create_empty_project(
        operation_id="workspace-entry-1",
        parent=str(parent),
        name="stockroom",
        display_name="Stockroom",
        source_message_ids=list(reversed(action["source_message_ids"])),
        default_worker_mode="fake",
    )
    project = created["project"]
    assert created["created"] is True
    assert Path(project["root"]).is_dir()
    assert list(Path(project["root"]).iterdir()) == []

    session = TaskAssistantSessionStore(workspace, project["project_key"]).read()
    source_messages = [item for item in session["timeline"] if item.get("actor") == "user"]
    assert [item["source"]["message_id"] for item in source_messages] == action["source_message_ids"]
    assert [item["content"] for item in source_messages] == ["想做库存工具", "第一版只记入库"]
    copied = source_messages[0]["attachments"][0]
    assert copied["source_attachment_id"] == file["id"]
    assert copied["id"] != file["id"]
    assert read_attachment(workspace, project["project_key"], Path(project["root"]), copied["id"])[2] == "SKU, quantity"
    assert created["session"]["available_source_message_ids"] == []
    store = TaskAssistantSessionStore(workspace, project["project_key"])
    store.append_message("accepted-start", "user", "开始")
    update_request(store, "accepted-start", text="开始", attempt=1, status="running", capture_workspace_reference=True)
    assert store.read()["assistant_requests"]["accepted-start"]["workspace_reference"]["messages"] == [
        {"message_id": "workspace-message-1", "content": "想做库存工具"},
        {"message_id": "workspace-message-2", "content": "第一版只记入库"},
    ]
    assert native_intake_sources(store.read(), ["accepted-start"]) == [
        {"message_id": "accepted-start", "content": "开始"},
    ]
    assert all(item["source"]["workspace_session_id"] == first["session"]["session_id"] for item in source_messages)
    assert session["workspace_binding"]["status"] == "pending"

    replay = service.create_empty_project(
        operation_id="workspace-entry-1",
        parent=str(parent),
        name="stockroom",
        display_name="Stockroom",
        source_message_ids=action["source_message_ids"],
        default_worker_mode="fake",
    )
    assert replay["project"]["project_key"] == project["project_key"]
    assert replay["operation"]["status"] == "completed"
    assert store.read()["workspace_binding"]["handoff_message_id"] == "accepted-start"
    with pytest.raises(WorkspaceEntryError, match="no longer available"):
        service.create_empty_project(operation_id="second-project", parent=str(parent), name="other",
                                     source_message_ids=["workspace-message-1"])
    service.send_message(message_id="different-project", text="I want a recipe tool.")
    assert offline_bot[-1][1] == []
    assert len([item for item in TaskAssistantSessionStore(workspace, project["project_key"]).read()["timeline"]
                if item.get("event") == "workspace_project_bound"]) == 1


def test_workspace_chat_only_recovers_recent_valid_attachments_within_turn_budget(tmp_path, offline_bot):
    service = WorkspaceProjectEntryService(tmp_path / "workspace")
    files = [service.upload_attachment({"name": f"file-{n}.txt", "data": base64.b64encode(b"a" * 5000).decode()})
             for n in range(7)]
    service.store.save_message("old-files", "Historical attachments", files[:6])
    service.send_message(message_id="last-file", text="This file is more recent.", attachment_ids=[files[-1]["id"]])
    references = offline_bot[-1][1]
    assert [item["id"] for item in references] == [files[-1]["id"], *(item["id"] for item in files[:5])]
    assert all(len(item["text"]) == 4000 and item["excerpt_truncated"] for item in references)

    _, path, _ = service.read_attachment(files[-1]["id"])
    path.write_text("Altered after upload.")
    service.send_message(message_id="missing-file", text="Can you still read that file?")
    unavailable = offline_bot[-1][1][0]
    assert unavailable["id"] == files[-1]["id"] and unavailable["status"] == "unavailable"
    assert "text" not in unavailable
    for index in range(22):
        service.store.save_message(f"filler-{index}", "Continue discussing the same app.", [])
    service.send_message(message_id="follow-up", text="What was in the more recent attachment?")
    assert offline_bot[-1][1] == []


def test_workspace_entry_does_not_overwrite_an_unclaimed_directory(tmp_path, offline_bot):
    workspace = tmp_path / "workspace"
    parent = tmp_path / "projects"
    workspace.mkdir()
    parent.mkdir()
    (parent / "stockroom").mkdir()
    service = WorkspaceProjectEntryService(workspace)
    service.send_message(message_id="m1", text="想做库存工具")

    for _ in range(2):
        with pytest.raises(WorkspaceEntryError) as failure:
            service.create_empty_project(
                operation_id="workspace-entry-conflict",
                parent=str(parent),
                name="stockroom",
                source_message_ids=["m1"],
                default_worker_mode="fake",
            )
        assert failure.value.code == "project_directory_conflict"
    assert (parent / "stockroom").is_dir()


def test_resume_directory_receipt_after_registration_interruption(tmp_path):
    from goodteam_os import workspace_entry

    workspace = tmp_path / "operator"
    parent = tmp_path / "projects"
    parent.mkdir()

    def fail_before_registration(*args, **kwargs):
        raise workspace_entry.ProjectImportError("registration_interrupted", "Test interruption")

    service = WorkspaceProjectEntryService(workspace, register_project=fail_before_registration)
    request = {"operation_id": "stable-entry", "parent": str(parent), "name": "stockroom",
               "source_message_ids": [], "default_worker_mode": "fake"}
    with pytest.raises(WorkspaceEntryError, match="Test interruption"):
        service.create_empty_project(**request)
    target = parent / "stockroom"
    identity = target.stat().st_ino

    receipt = WorkspaceProjectEntryService(workspace).create_empty_project(**request)
    assert receipt["project"]["root"] == str(target.resolve())
    assert target.stat().st_ino == identity

    target.rename(parent / "changed-stockroom")
    target.mkdir()
    with pytest.raises(WorkspaceEntryError, match="saved directory changed"):
        service.create_empty_project(**request)


def test_create_and_start_uses_one_explicit_current_message_and_original_project_request(tmp_path, monkeypatch, offline_bot):
    from goodteam_os import assistant_requests

    workspace = tmp_path / "operator"
    parent = tmp_path / "projects"
    parent.mkdir()
    bot = WorkspaceProjectEntryService(workspace)
    bot.send_message(message_id="scope", text="第一版只记入库")
    original = "新建库存项目并实现入库"
    bot.send_message(message_id="implement", text=original)
    executions = []
    observed = threading.Event()

    def capture(*args, **kwargs):
        executions.append(kwargs)
        observed.set()

    monkeypatch.setattr(assistant_requests, "_execute_accepted", capture)

    request = {"operation_id": "project-and-start", "parent": str(parent), "name": "stockroom",
               "source_message_ids": ["scope", "implement"], "default_worker_mode": "fake"}
    with pytest.raises(WorkspaceEntryError, match="current selected"):
        bot.create_empty_project(**request, start_message_id="scope")
    assert not (parent / "stockroom").exists()

    result = bot.create_empty_project(**request, start_message_id="implement")
    assert result["operation"]["start_request_accepted"] is True
    assert observed.wait(5)
    assert len(executions) == 1
    assert bot.create_empty_project(**request, start_message_id="implement")["project"] == result["project"]
    key = result["project"]["project_key"]
    state = TaskAssistantSessionStore(workspace, key).read()
    [(message_id, accepted)] = state["assistant_requests"].items()
    assert accepted["text"] == original
    assert [item["message_id"] for item in accepted["workspace_reference"]["messages"]] == ["scope", "implement"]
    assert state["workspace_binding"]["handoff_message_id"] == message_id
    assert native_intake_sources(state, [message_id]) == [{"message_id": message_id, "content": original}]
    later = TaskAssistantSessionStore(workspace, key)
    later.append_message("unrelated", "user", "Arrange a separate maintenance task.")
    update_request(later, "unrelated", text="Arrange a separate maintenance task.", attempt=1,
                   status="running", capture_workspace_reference=True)
    assert "workspace_reference" not in later.read()["assistant_requests"]["unrelated"]
