from pathlib import Path

import pytest

from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.workspace_entry import WorkspaceEntryError, WorkspaceProjectEntryService


def test_workspace_chat_binds_original_messages_and_replays_empty_project_entry(tmp_path):
    workspace = tmp_path / "workspace"
    parent = tmp_path / "projects"
    workspace.mkdir()
    parent.mkdir()
    service = WorkspaceProjectEntryService(workspace)

    first = service.send_message(message_id="workspace-message-1", text="想做库存工具")
    second = service.send_message(message_id="workspace-message-2", text="第一版只记入库")
    action = next(item["details"]["entry_action"] for item in reversed(second["session"]["timeline"])
                  if item.get("details", {}).get("entry_action"))
    assert action["source_message_ids"] == ["workspace-message-1", "workspace-message-2"]
    assert first["session"]["session_id"] == second["session"]["session_id"]

    created = service.create_empty_project(
        operation_id="workspace-entry-1",
        parent=str(parent),
        name="stockroom",
        display_name="Stockroom",
        source_message_ids=action["source_message_ids"],
        default_worker_mode="fake",
    )
    project = created["project"]
    assert created["created"] is True
    assert Path(project["root"]).is_dir()
    assert list(Path(project["root"]).iterdir()) == []

    session = TaskAssistantSessionStore(workspace, project["project_key"]).read()
    source_messages = [item for item in session["timeline"] if item.get("actor") == "user"]
    assert [item["message_id"] for item in source_messages] == action["source_message_ids"]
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
    assert len([item for item in TaskAssistantSessionStore(workspace, project["project_key"]).read()["timeline"]
                if item.get("event") == "workspace_project_bound"]) == 1


def test_workspace_entry_does_not_overwrite_an_unclaimed_directory(tmp_path):
    workspace = tmp_path / "workspace"
    parent = tmp_path / "projects"
    workspace.mkdir()
    parent.mkdir()
    (parent / "stockroom").mkdir()
    service = WorkspaceProjectEntryService(workspace)
    service.send_message(message_id="m1", text="想做库存工具")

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
