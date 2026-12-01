"""Workspace-scoped conversation and project-entry records.

The workspace conversation owns only the pre-project discussion and the
idempotent project-entry receipt. Project tasks, approvals, batches and Worker
execution continue to live in their existing project stores.
"""
from __future__ import annotations

import fcntl
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from goodteam_os import state_documents
from goodteam_os.project_import import ProjectImportError, import_project
from goodteam_os.project_runtime import normalize_project_key
from goodteam_os.task_assistant_session import TaskAssistantSessionStore


SCHEMA_VERSION = "workspace_conversation.v1"
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class WorkspaceEntryError(ValueError):
    """A user-actionable workspace conversation or project-entry failure."""

    def __init__(self, code: str, message: str, *, status: int = 409,
                 details: dict[str, object] | None = None,
                 recovery: list[str] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}
        self.recovery = recovery or []


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _message_id(value: object, *, label: str = "message_id") -> str:
    identifier = str(value or "").strip()
    if not identifier or len(identifier) > 256 or any(ord(char) < 32 for char in identifier):
        raise WorkspaceEntryError("invalid_workspace_message", f"{label} must be a non-empty text identifier.", status=400)
    return identifier


def _text(value: object, *, label: str, maximum: int = 32_000) -> str:
    text = str(value or "").strip()
    if not text or len(text) > maximum or any(ord(char) < 32 and char not in "\n\r\t" for char in text):
        raise WorkspaceEntryError("invalid_workspace_message", f"{label} must be non-empty text.", status=400)
    return text


def _validate_name(value: object) -> str:
    name = str(value or "").strip()
    if not name or name in {".", ".."} or "\x00" in name or "/" in name or "\\" in name or ".." in name:
        raise WorkspaceEntryError(
            "invalid_project_name",
            "Project name must be one directory name without path separators.",
            status=400,
            recovery=["choose_project_name"],
        )
    return name


def _source_rows(session: dict[str, object], source_message_ids: list[str]) -> list[dict[str, object]]:
    wanted = [str(item) for item in source_message_ids]
    if len(set(wanted)) != len(wanted):
        raise WorkspaceEntryError("invalid_source_messages", "Selected workspace messages must be distinct.", status=409)
    by_id = {
        str(item.get("message_id")): item
        for item in session.get("timeline", [])
        if item.get("actor") == "user" and item.get("message_id")
    }
    missing = [identifier for identifier in wanted if identifier not in by_id]
    if missing:
        raise WorkspaceEntryError(
            "source_messages_unavailable",
            "The selected workspace messages are no longer available.",
            status=409,
            details={"missing_message_ids": missing},
            recovery=["reload_workspace_chat"],
        )
    return [dict(by_id[identifier]) for identifier in wanted]


class WorkspaceConversationStore:
    """Durable workspace chat, separate from project task and approval stores."""

    def __init__(self, workspace: Path):
        self.workspace = Path(workspace)
        self.path = self.workspace / "state" / "workspace-conversation.json"
        state_documents.ensure_storage_config(self.path)
        self.lock_path = self.path.with_suffix(".lock")
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(self.path), threading.Lock())

    def read(self) -> dict[str, object]:
        if not state_documents.exists(self.path):
            return self._empty()
        payload = state_documents.read_json(self.path)
        if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
            raise WorkspaceEntryError("workspace_session_invalid", "The workspace conversation record is invalid.", status=500,
                                      recovery=["repair_workspace_session"])
        return payload

    def ensure(self) -> dict[str, object]:
        if state_documents.exists(self.path):
            return self.read()
        return self._mutate(lambda session: session)

    def _empty(self) -> dict[str, object]:
        return {
            "schema_version": SCHEMA_VERSION,
            "session_id": "workspace-" + uuid4().hex,
            "status": "ready",
            "timeline": [],
            "entry_operations": {},
            "active_project": None,
        }

    def _mutate(self, operation):
        with self._lock, state_documents.document_lock(self.path):
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                session = self.read()
                updated = operation(session)
                self._write(updated)
                return updated
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)

    def _write(self, payload: dict[str, object]) -> None:
        if state_documents.database_configured():
            state_documents.write_json(self.path, payload, storage_root=self.workspace)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            temporary = Path(handle.name)
        try:
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _same_entry(existing: dict[str, object], fields: dict[str, object]) -> bool:
        return all(existing.get(key) == value for key, value in fields.items())

    def append_exchange(self, message_id: str, text: str, reply: str, *, details: dict[str, object]) -> dict[str, object]:
        identifier = _message_id(message_id)
        content = _text(text, label="Workspace message")
        assistant_id = f"reply:{identifier}"
        reply_text = _text(reply, label="Workspace reply")

        def mutate(session):
            timeline = list(session.get("timeline", []))
            user_fields = {"actor": "user", "event": "message", "content": content, "details": {"scope": "workspace"}}
            existing_user = next((item for item in timeline if item.get("message_id") == identifier), None)
            if existing_user is None:
                timeline.append({"message_id": identifier, **user_fields, "sequence": len(timeline) + 1, "created_at": _now()})
            elif not self._same_entry(existing_user, user_fields):
                raise WorkspaceEntryError("message_id_conflict", "This workspace message ID already contains different content.", status=409,
                                          recovery=["retry_with_new_message_id"])

            assistant_fields = {"actor": "assistant", "event": "reply", "content": reply_text,
                                "details": details, "run_id": ""}
            existing_reply = next((item for item in timeline if item.get("message_id") == assistant_id), None)
            if existing_reply is None:
                timeline.append({"message_id": assistant_id, **assistant_fields, "sequence": len(timeline) + 1, "created_at": _now()})
            elif not self._same_entry(existing_reply, assistant_fields):
                raise WorkspaceEntryError("workspace_reply_conflict", "The saved workspace reply does not match this request.", status=409,
                                          recovery=["reload_workspace_chat"])
            session["timeline"] = timeline
            session["status"] = "ready"
            return session

        return self._mutate(mutate)

    def begin_entry(self, operation_id: str, *, parent: Path, name: str,
                    source_message_ids: list[str], display_name: str) -> dict[str, object]:
        identifier = _message_id(operation_id, label="operation_id")
        parent_path = parent.resolve(strict=True)
        target_path = parent_path / name

        def mutate(session):
            operations = session.setdefault("entry_operations", {})
            current = operations.get(identifier)
            if current is not None:
                if (current.get("parent") != str(parent_path) or current.get("name") != name
                        or current.get("source_message_ids") != list(source_message_ids)):
                    raise WorkspaceEntryError("entry_operation_conflict", "This entry operation was already used for another project.", status=409,
                                              recovery=["start_new_project_entry"])
                return session
            operations[identifier] = {
                "operation_id": identifier,
                "status": "creating",
                "parent": str(parent_path),
                "name": name,
                "target_path": str(target_path),
                "display_name": display_name,
                "source_message_ids": list(source_message_ids),
                "created_at": _now(),
                "updated_at": _now(),
            }
            return session

        return self._mutate(mutate)

    def update_entry(self, operation_id: str, **values) -> dict[str, object]:
        identifier = _message_id(operation_id, label="operation_id")

        def mutate(session):
            operation = session.setdefault("entry_operations", {}).get(identifier)
            if operation is None:
                raise WorkspaceEntryError("entry_operation_missing", "The project-entry operation is unavailable.", status=409,
                                          recovery=["reload_workspace_chat"])
            operation.update(values, updated_at=_now())
            if values.get("status") == "completed" and values.get("project"):
                session["active_project"] = dict(values["project"])
            return session

        return self._mutate(mutate)


class WorkspaceProjectEntryService:
    """First vertical slice from workspace chat to an empty registered project."""

    def __init__(self, workspace: Path):
        self.workspace = Path(workspace)
        self.store = WorkspaceConversationStore(self.workspace)

    @staticmethod
    def _runtime_view() -> dict[str, object]:
        try:
            from goodteam_os.providers import ProviderStore

            settings = ProviderStore().view()
            configured = bool(settings.get("active"))
            return {
                "scope": "workspace",
                "provider_status": "configured" if configured else "available_via_native_login_or_settings",
                "configured": configured,
                "agent_settings_url": "/settings?section=agents&return=%2F",
            }
        except Exception:
            return {
                "scope": "workspace",
                "provider_status": "settings_unavailable",
                "configured": False,
                "agent_settings_url": "/settings?section=agents&return=%2F",
            }

    def session(self) -> dict[str, object]:
        session = self.store.ensure()
        return {
            **session,
            "runtime": self._runtime_view(),
            "default_parent": str(Path.home().resolve()),
            "available_actions": ["create_empty_project", "open_projects"],
        }

    @staticmethod
    def _project_name(timeline: list[dict[str, object]]) -> str:
        text = " ".join(str(item.get("content", "")) for item in timeline if item.get("actor") == "user")
        lowered = text.lower()
        if "库存" in text:
            return "库存工具"
        if "inventory" in lowered:
            return "Inventory Tool"
        for token in ("project", "项目", "tool", "工具", "app", "应用"):
            if token in text:
                candidate = text.split(token, 1)[0].strip(" ，,。.!！")
                if candidate:
                    return candidate[-24:]
        return "新项目"

    @classmethod
    def _reply_for(cls, session: dict[str, object], text: str, message_id: str) -> tuple[str, dict[str, object]]:
        user_messages = [item for item in session.get("timeline", []) if item.get("actor") == "user"]
        current = {"message_id": message_id, "content": text, "actor": "user"}
        all_messages = [*user_messages, current]
        all_text = " ".join(str(item.get("content", "")) for item in all_messages)
        lowered = all_text.lower()
        project_like = any(term in all_text for term in ("项目", "工具", "系统", "应用", "库存")) or "inventory" in lowered
        if project_like:
            display_name = cls._project_name(all_messages)
            source_ids = [str(item.get("message_id")) for item in all_messages]
            if any("\u3400" <= char <= "\u9fff" for char in all_text):
                response = (
                    f"我记下了这个方向。当前需求共有 {len(source_ids)} 条原话，创建项目后会原样交给项目 Manager。"
                    "你可以继续补充第一版约束，也可以现在创建一个空项目。"
                )
            else:
                response = (
                    f"I have captured this direction. The project will receive all {len(source_ids)} original message(s) "
                    "after it is created. Add any first-version constraints, or create an empty project now."
                )
            return response, {
                "entry_action": {
                    "kind": "create_empty_project",
                    "display_name": display_name,
                    "source_message_ids": source_ids,
                    "constraints": [str(item.get("content", "")) for item in all_messages],
                }
            }
        if any("\u3400" <= char <= "\u9fff" for char in all_text):
            return (
                "可以先说说想做什么、第一版需要包含什么。明确项目起点后，我会保留这些原话，再接到项目 Manager。"
            ), {"entry_action": None}
        return (
            "Tell me what you want to build and what the first version should include. I will keep the original words "
            "and pass them to the project Manager once you choose a project start."
        ), {"entry_action": None}

    def send_message(self, *, message_id: str, text: str) -> dict[str, object]:
        identifier = _message_id(message_id)
        content = _text(text, label="Workspace message")
        current = self.store.ensure()
        existing = next((item for item in current.get("timeline", []) if item.get("message_id") == f"reply:{identifier}"), None)
        if existing is not None:
            return {"accepted": True, "message_id": identifier, "session": self.session()}
        reply, details = self._reply_for(current, content, identifier)
        updated = self.store.append_exchange(identifier, content, reply, details=details)
        return {"accepted": True, "message_id": identifier, "session": {**updated, "runtime": self._runtime_view(),
                "default_parent": str(Path.home().resolve()), "available_actions": ["create_empty_project", "open_projects"]}}

    def create_empty_project(self, *, operation_id: str, parent: str, name: str,
                             source_message_ids: list[str], display_name: str = "",
                             default_model_profile: str = "balanced", default_worker_mode: str = "codex") -> dict[str, object]:
        identifier = _message_id(operation_id, label="operation_id")
        raw_parent = str(parent or "").strip() or str(Path.home())
        parent_path = Path(raw_parent).expanduser()
        if not parent_path.is_absolute():
            raise WorkspaceEntryError("invalid_project_parent", "Choose an absolute folder for the new project.", status=400,
                                      recovery=["choose_project_parent"])
        try:
            parent_path = parent_path.resolve(strict=True)
        except FileNotFoundError as exc:
            raise WorkspaceEntryError("project_parent_not_found", "The project location does not exist.", status=404,
                                      details={"parent": raw_parent}, recovery=["choose_project_parent"]) from exc
        if not parent_path.is_dir():
            raise WorkspaceEntryError("project_parent_not_directory", "The project location is not a directory.", status=400,
                                      recovery=["choose_project_parent"])
        project_name = _validate_name(name)
        session = self.store.ensure()
        sources = _source_rows(session, source_message_ids)
        project_display_name = str(display_name or project_name).strip() or project_name
        existing_operation = identifier in dict(session.get("entry_operations") or {})
        self.store.begin_entry(identifier, parent=parent_path, name=project_name,
                               source_message_ids=[str(item["message_id"]) for item in sources],
                               display_name=project_display_name)
        latest = self.store.read()["entry_operations"][identifier]
        target = Path(str(latest["target_path"]))
        try:
            if target.exists():
                if not existing_operation:
                    self.store.update_entry(identifier, status="conflict", error={"code": "project_directory_conflict",
                                                                                   "message": "A directory with this name already exists."})
                    raise WorkspaceEntryError("project_directory_conflict", "A directory with this name already exists.", status=409,
                                              details={"path": str(target)}, recovery=["choose_project_name", "choose_project_parent"])
            else:
                target.mkdir()
            self.store.update_entry(identifier, status="directory_created", target_path=str(target.resolve()))
            imported = import_project(
                self.workspace,
                str(target),
                display_name=project_display_name,
                requested_key=project_display_name,
                default_model_profile=default_model_profile,
                default_worker_mode=default_worker_mode,
            )
        except FileExistsError as exc:
            raise WorkspaceEntryError("project_directory_conflict", "A directory with this name already exists.", status=409,
                                      details={"path": str(target)}, recovery=["choose_project_name", "choose_project_parent"]) from exc
        except ProjectImportError as exc:
            self.store.update_entry(identifier, status="directory_created", error={"code": exc.code, "message": str(exc), "details": exc.details})
            raise WorkspaceEntryError(exc.code, str(exc), status=409, details={**exc.details, "operation_id": identifier,
                                      "path": str(target)}, recovery=["retry_project_entry", "return_to_workspace"]) from exc
        except OSError as exc:
            self.store.update_entry(identifier, status="directory_created", error={"code": "project_directory_unavailable", "message": str(exc)})
            raise WorkspaceEntryError("project_directory_unavailable", "The project directory could not be created.", status=409,
                                      details={"operation_id": identifier, "path": str(target)}, recovery=["retry_project_entry", "choose_project_parent"]) from exc

        project = dict(imported.get("project", {}) or {})
        key = normalize_project_key(str(project.get("project_key", "")))
        root = Path(str(project.get("root", target)))
        self._bind_sources(identifier, key, root, sources, project_display_name)
        self.store.update_entry(identifier, status="completed", project=project, error=None)
        operation = self.store.read()["entry_operations"][identifier]
        return {
            "accepted": True,
            "created": bool(imported.get("created")),
            "operation": operation,
            "project": project,
            "source_message_ids": [str(item["message_id"]) for item in sources],
            "home_url": f"/projects/{key}/work",
            "session": self.session(),
        }

    def _bind_sources(self, operation_id: str, project_key: str, root: Path,
                      sources: list[dict[str, object]], display_name: str) -> None:
        store = TaskAssistantSessionStore(self.workspace, project_key)
        store.initialize_context({"mode": "new_project", "confidence": "high", "evidence": ["workspace_entry"]})
        session_id = str(self.store.read().get("session_id", ""))
        for source in sources:
            source_id = str(source["message_id"])
            store.append_message(
                source_id,
                "user",
                str(source.get("content", "")),
                attachments=list(source.get("details", {}).get("attachments", []) or []),
                source={"scope": "workspace", "workspace_session_id": session_id,
                        "sequence": source.get("sequence"), "operation_id": operation_id},
            )
        binding = {
            "scope": "workspace",
            "status": "pending",
            "workspace_session_id": session_id,
            "operation_id": operation_id,
            "source_message_ids": [str(item["message_id"]) for item in sources],
            "source_messages": [{"message_id": str(item["message_id"]), "content": str(item.get("content", "")),
                                 "sequence": item.get("sequence"), "created_at": item.get("created_at")} for item in sources],
            "display_name": display_name,
            "bound_at": _now(),
        }
        store.set_workspace_binding(binding)
        store.append_event(
            f"workspace-bind:{operation_id}",
            "workspace_project_bound",
            content="Workspace requirements are available in this project conversation.",
            details={"operation_id": operation_id, "workspace_session_id": session_id,
                     "source_message_ids": binding["source_message_ids"], "status": "pending"},
        )
