"""Workspace-scoped conversation and project-entry records.

The workspace conversation owns only the pre-project discussion and the
idempotent project-entry receipt. Project tasks, approvals, batches and Worker
execution continue to live in their existing project stores.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from goodteam_os import state_documents, workspace_bot
from goodteam_os._project_files import descriptor_identity, entry_identity, open_directory_at
from goodteam_os.conversation_attachments import read_attachment, resolve_attachments, upload_attachment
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


def source_window(session):
    boundary = session.get("source_boundary", 0)
    return [item for item in session.get("timeline", []) if item.get("sequence", 0) > boundary]


def _source_rows(session: dict[str, object], source_message_ids: list[str], *, replay=False) -> list[dict[str, object]]:
    wanted = [str(item) for item in source_message_ids]
    if len(set(wanted)) != len(wanted):
        raise WorkspaceEntryError("invalid_source_messages", "Selected workspace messages must be distinct.", status=409)
    by_id = {
        str(item.get("message_id")): item
        for item in (session.get("timeline", []) if replay else source_window(session))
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
    return sorted((dict(by_id[identifier]) for identifier in wanted), key=lambda item: item["sequence"])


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

    @contextmanager
    def operation_lock(self, scope, identifier, *, blocking=True):
        key = hashlib.sha256(f"{scope}:{identifier}".encode()).hexdigest()
        directory = self.path.parent / "workspace-operation-locks"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / key
        with path.open("a", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError as exc:
                raise WorkspaceEntryError("workspace_busy", "A workspace request is still running.",
                                          recovery=["reload_workspace_chat"]) from exc
            yield

    def save_message(self, identifier, content, attachments):
        def mutate(session):
            timeline = session["timeline"]
            fields = {"actor": "user", "event": "message", "content": content,
                      "details": {"scope": "workspace"}}
            if attachments:
                fields["attachments"] = attachments
            previous = next((item for item in timeline if item["message_id"] == identifier), None)
            if previous is None:
                timeline.append({"message_id": identifier, **fields, "sequence": len(timeline) + 1,
                                 "created_at": _now()})
            elif not self._same_entry(previous, fields) or previous.get("attachments", []) != attachments:
                raise WorkspaceEntryError("message_id_conflict", "This workspace message ID has different input.")
            return session
        return self._mutate(mutate)

    def save_reply(self, identifier, reply, details):
        def mutate(session):
            timeline = session["timeline"]
            timeline.append({"message_id": f"reply:{identifier}", "actor": "assistant", "event": "reply",
                             "content": reply, "details": details, "sequence": len(timeline) + 1,
                             "created_at": _now()})
            return session
        return self._mutate(mutate)

    def begin_entry(self, operation_id: str, *, parent: Path, name: str,
                    source_message_ids: list[str], display_name: str, start_message_id="") -> dict[str, object]:
        identifier = _message_id(operation_id, label="operation_id")
        parent_path = parent.resolve(strict=True)
        target_path = parent_path / name

        def mutate(session):
            operations = session.setdefault("entry_operations", {})
            current = operations.get(identifier)
            if current is not None:
                if (current.get("parent") != str(parent_path) or current.get("name") != name
                        or current.get("source_message_ids") != list(source_message_ids)
                        or current.get("display_name") != display_name
                        or current.get("start_message_id", "") != start_message_id):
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
                "start_message_id": start_message_id,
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
            was_complete = operation.get("status") == "completed"
            operation.update(values, updated_at=_now())
            if not was_complete and values.get("status") == "completed" and values.get("project"):
                session["active_project"] = dict(values["project"])
                selected = set(operation.get("source_message_ids", []))
                sequences = [item["sequence"] for item in session["timeline"]
                             if item["message_id"] in selected or item["message_id"].removeprefix("reply:") in selected]
                if sequences:
                    session["source_boundary"] = max(session.get("source_boundary", 0), max(sequences))
            return session

        return self._mutate(mutate)


class WorkspaceProjectEntryService:
    """First vertical slice from workspace chat to an empty registered project."""

    def __init__(self, workspace: Path):
        self.workspace = Path(workspace)
        self.store = WorkspaceConversationStore(self.workspace)

    def session(self):
        session = self.store.ensure()
        return {**session, "runtime": workspace_bot.runtime_view(),
                "default_parent": str(Path.home().resolve()),
                "available_actions": ["create_empty_project", "open_projects"],
                "available_source_message_ids": [item["message_id"] for item in source_window(session)
                                                 if item["actor"] == "user"]}

    def _attachment_scope(self):
        return self.store.ensure()["session_id"], self.store.path

    def upload_attachment(self, request):
        session_id, root = self._attachment_scope()
        return upload_attachment(self.workspace, session_id, root, request,
                                 directory=self.store.path.parent / "workspace-attachments",
                                 url_prefix="/api/workspace/chat/attachments")

    def read_attachment(self, identifier):
        session_id, root = self._attachment_scope()
        return read_attachment(self.workspace, session_id, root, identifier,
                               directory=self.store.path.parent / "workspace-attachments")

    def send_message(self, *, message_id, text, attachment_ids=None):
        identifier = _message_id(message_id)
        if identifier.startswith("reply:"):
            raise WorkspaceEntryError("invalid_workspace_message", "Reserved workspace message ID.", status=400)
        content = _text(text, label="Workspace message")
        session_id, root = self._attachment_scope()
        attachments = resolve_attachments(self.workspace, session_id, root,
                                         [] if attachment_ids is None else attachment_ids,
                                         directory=self.store.path.parent / "workspace-attachments")
        with self.store.operation_lock("chat", session_id, blocking=False):
            saved = self.store.save_message(identifier, content, attachments)
            if any(item["message_id"] == f"reply:{identifier}" for item in saved["timeline"]):
                return {"accepted": True, "message_id": identifier, "session": self.session()}
            position = next(item["sequence"] for item in saved["timeline"] if item["message_id"] == identifier)
            history = [item for item in source_window(saved) if item["sequence"] <= position]
            if not history:
                raise WorkspaceEntryError("workspace_source_closed", "This message belongs to an earlier project entry.")
            references = [{"name": item["name"], "text": self.read_attachment(item["id"])[2][:4000]}
                          for item in attachments]
            try:
                response = workspace_bot.run_workspace_turn(history, references)
            except workspace_bot.WorkspaceBotError as exc:
                raise WorkspaceEntryError(exc.code, str(exc), status=503,
                                          recovery=["retry_workspace_message", "open_agent_settings"]) from exc
            reply = _text(response["text"], label="Workspace reply")
            action = None
            if response["project_name"].strip():
                # The model can suggest opening the form. All paths, message IDs,
                # confirmations and operations are selected and checked by the host.
                action = {"kind": "create_empty_project", "display_name": response["project_name"].strip()[:120],
                          "source_message_ids": [item["message_id"] for item in history if item["actor"] == "user"]}
            self.store.save_reply(identifier, reply, {"entry_action": action, "native_turn": {
                "thread_id": response["thread_id"], "turn_id": response["turn_id"],
            }})
        return {"accepted": True, "message_id": identifier, "session": self.session()}

    def create_empty_project(self, *, operation_id: str, parent: str, name: str,
                             source_message_ids: list[str], display_name: str = "", start_message_id: str = "",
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
        from goodteam_os.service import service_state_dir, task_input_state_dir

        target = parent_path / project_name
        if any(target.is_relative_to(root) or root.is_relative_to(target)
               for root in (self.workspace.resolve(), service_state_dir().resolve(), task_input_state_dir().resolve())):
            raise WorkspaceEntryError("project_root_not_isolated", "Choose a location outside GoodTeam's state directories.")
        session = self.store.ensure()
        with self.store.operation_lock("entry", session["session_id"]):
            return self._create_empty_project(identifier, parent_path, project_name, source_message_ids,
                                              display_name, default_model_profile, default_worker_mode, start_message_id)

    def _create_empty_project(self, identifier, parent_path, project_name, source_message_ids,
                              display_name, default_model_profile, default_worker_mode, start_message_id):
        session = self.store.read()
        existing = (session.get("entry_operations") or {}).get(identifier)
        sources = _source_rows(session, source_message_ids, replay=bool(existing))
        start_source = None
        if start_message_id:
            start_source = next((item for item in sources if item["message_id"] == start_message_id), None)
            latest_user = next((item for item in reversed(source_window(session)) if item["actor"] == "user"), None)
            if start_source is None or (not existing and start_source != latest_user):
                raise WorkspaceEntryError("invalid_start_message", "Choose the current selected workspace request to start.")
        project_display_name = str(display_name or project_name).strip() or project_name
        self.store.begin_entry(identifier, parent=parent_path, name=project_name,
                               source_message_ids=[str(item["message_id"]) for item in sources],
                               display_name=project_display_name, start_message_id=start_message_id)
        latest = self.store.read()["entry_operations"][identifier]
        target = Path(str(latest["target_path"]))
        try:
            with self._claimed_directory(parent_path, project_name, identifier, latest):
                if latest.get("status") == "completed":
                    project = latest["project"]
                    created = False
                else:
                    imported = import_project(
                        self.workspace, str(target), display_name=project_display_name,
                        requested_key=project_display_name, default_model_profile=default_model_profile,
                        default_worker_mode=default_worker_mode,
                        expected_root_identity=tuple(self.store.read()["entry_operations"][identifier]["target_identity"]),
                    )
                    project = imported["project"]
                    created = bool(imported.get("created"))
                    self._bind_sources(identifier, project["project_key"], target, sources, project_display_name)
                    self.store.update_entry(identifier, status="completed", project=project, error=None)
                if start_source is not None and not latest.get("start_request_accepted"):
                    self._start_project_request(project, identifier, start_source)
                    self.store.update_entry(identifier, start_request_accepted=True)
        except ProjectImportError as exc:
            raise WorkspaceEntryError(exc.code, str(exc), details={**exc.details, "operation_id": identifier,
                                      "path": str(target)}, recovery=["retry_project_entry", "return_to_workspace"]) from exc
        except OSError as exc:
            raise WorkspaceEntryError("project_directory_unavailable", "The project directory could not be verified.",
                                      details={"operation_id": identifier, "path": str(target)},
                                      recovery=["retry_project_entry", "choose_project_parent"]) from exc

        key = normalize_project_key(str(project["project_key"]))
        return {
            "accepted": True, "created": created,
            "operation": self.store.read()["entry_operations"][identifier], "project": project,
            "source_message_ids": [str(item["message_id"]) for item in sources],
            "home_url": f"/projects/{key}/work", "session": self.session(),
        }

    def _start_project_request(self, project, operation_id, source):
        from goodteam_os.assistant_requests import execute_message
        from goodteam_os.task_assistant import TaskAssistantService

        key, root = project["project_key"], Path(project["root"])
        project_store = TaskAssistantSessionStore(self.workspace, key)
        binding = project_store.read().get("workspace_binding") or {}
        message_id = "workspace-start:" + hashlib.sha256(
            f"{self.store.read()['session_id']}:{operation_id}".encode()
        ).hexdigest()
        if binding.get("operation_id") != operation_id and message_id not in project_store.read().get("assistant_requests", {}):
            raise WorkspaceEntryError("workspace_binding_changed", "This workspace entry is no longer current in the project.")
        files = binding.get("source_messages", [])
        attachments = next((item["attachments"] for item in files if item["message_id"] == source["message_id"]), [])
        previous = project_store.read().get("assistant_requests", {}).get(message_id)
        execute_message(
            TaskAssistantService(self.workspace, project_config=Path(project["config_path"])),
            project_key=key, root=root, text=source["content"], message_id=message_id,
            attachments=previous["attachments"] if previous else [item["id"] for item in attachments],
            workspace_start_operation=operation_id, background=True,
        )

    @contextmanager
    def _claimed_directory(self, parent, name, identifier, receipt):
        parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        path = parent / name

        def conflict(message):
            return WorkspaceEntryError("project_directory_conflict", message, details={"path": str(path)},
                                       recovery=["choose_project_name", "choose_project_parent"])

        try:
            parent_identity = list(descriptor_identity(parent_fd))
            if receipt.get("parent_identity") is not None and receipt.get("parent_identity") != parent_identity:
                raise conflict("The parent directory changed. Select a location and start a new operation.")
            if receipt.get("status") == "conflict":
                raise conflict("This operation found an existing directory. Choose a different location or name.")
            if receipt.get("parent_identity") is None:
                receipt = self.store.update_entry(identifier, parent_identity=parent_identity)["entry_operations"][identifier]
            if receipt.get("target_identity") is None:
                try:
                    os.mkdir(name, dir_fd=parent_fd)
                except FileExistsError as exc:
                    self.store.update_entry(identifier, status="conflict")
                    raise conflict("A directory with this name already exists.") from exc
                target_fd = open_directory_at(parent_fd, name, create=False)
                if target_fd is None:
                    raise conflict("The new directory changed before it could be registered.")
                try:
                    target_identity = list(descriptor_identity(target_fd))
                    receipt = self.store.update_entry(identifier, status="directory_created",
                        parent_identity=parent_identity, target_identity=target_identity)["entry_operations"][identifier]
                finally:
                    os.close(target_fd)

            def verify():
                try:
                    real_parent = parent.stat(follow_symlinks=False)
                    matches = ((real_parent.st_dev, real_parent.st_ino) == tuple(parent_identity)
                               and entry_identity(parent_fd, name) == tuple(receipt["target_identity"]))
                except FileNotFoundError:
                    matches = False
                if not matches:
                    raise conflict("The saved directory changed. Select a location and start a new operation.")

            verify()
            yield
            verify()
        finally:
            os.close(parent_fd)

    def _bind_sources(self, operation_id: str, project_key: str, root: Path,
                      sources: list[dict[str, object]], display_name: str, *, mode="new_project") -> None:
        if not sources:
            return
        store = TaskAssistantSessionStore(self.workspace, project_key)
        session_id = self.store.read()["session_id"]
        source_messages = []
        for source in sources:
            source_id = str(source["message_id"])
            files = []
            for reference in source.get("attachments", []):
                original, path, _ = self.read_attachment(reference["id"])
                destination = upload_attachment(self.workspace, project_key, root, {
                    "name": original["name"], "data": base64.b64encode(path.read_bytes()).decode("ascii"),
                })
                files.append({**destination, "source_attachment_id": original["id"]})
            source_messages.append({"message_id": source_id, "content": source["content"],
                "sequence": source["sequence"], "created_at": source["created_at"], "attachments": files})

        from goodteam_os.assistant_requests import conversation_lock

        with conversation_lock(store, blocking=True):
            store.initialize_context({"mode": mode, "confidence": "high", "evidence": ["workspace_entry"]})
            store.bind_workspace_sources({
                "scope": "workspace", "status": "pending", "workspace_session_id": session_id,
                "operation_id": operation_id, "source_message_ids": [item["message_id"] for item in source_messages],
                "source_messages": source_messages, "display_name": display_name, "bound_at": _now(),
            })
