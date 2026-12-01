"""[INPUT]: 项目身份、会话文档与事务锁。
[OUTPUT]: 持久化会话时间线，可将事件与对应状态一次提交。
[POS]: 助手会话原始记录。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from goodteam_os.project_runtime import normalize_project_key
from goodteam_os.database import database_configured
from goodteam_os import state_documents


SCHEMA_VERSION = "task_assistant_session.v2"
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_NO_TEAM_CONFIRMATION = object()
_WORKSPACE_START_COMMANDS = {"开始", "开始吧", "先做第一步", "start", "begin", "go ahead", "let's start", "lets start"}


def workspace_reference_for_request(session, *, text, message_id, explicit_operation=""):
    binding = session.get("workspace_binding")
    if explicit_operation and (not binding or binding.get("operation_id") != explicit_operation):
        raise ValueError("This workspace handoff is no longer current in the project.")
    if not binding or binding.get("status") != "pending":
        return None
    if not explicit_operation and text.strip().lower().rstrip("。.!！") not in _WORKSPACE_START_COMMANDS:
        return None
    binding.update(status="started", handoff_message_id=message_id, started_at=_now())
    return {"workspace_session_id": binding["workspace_session_id"], "operation_id": binding["operation_id"],
            "messages": [{"message_id": item["message_id"], "content": item["content"]}
                         for item in binding.get("source_messages", [])]}


class TaskAssistantSessionStore:
    def __init__(self, workspace: Path, project_key: str):
        self.workspace = Path(workspace)
        self.project_key = normalize_project_key(project_key)
        self.path = self.workspace / "state" / "projects" / self.project_key / "task-assistant-session.json"
        state_documents.ensure_storage_config(self.path)
        self.lock_path = self.path.with_suffix(".lock")
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(self.path), threading.Lock())

    def read(self) -> dict[str, object]:
        if not state_documents.exists(self.path):
            return self._empty()
        payload = state_documents.read_json(self.path)
        if not isinstance(payload, dict):
            raise ValueError("Task Assistant session is invalid")
        version = str(payload.get("schema_version", ""))
        if version != SCHEMA_VERSION:
            raise ValueError("Task Assistant session is invalid")
        return payload

    def append_message(
        self,
        message_id: str,
        actor: str,
        content: str,
        run_id: str = "",
        attachments: list[dict] | None = None,
        source: dict[str, object] | None = None,
    ) -> dict[str, object]:
        identifier = str(message_id).strip()
        if not identifier or actor not in {"user", "task_assistant", "system"} or not str(content).strip():
            raise ValueError("Task Assistant message is invalid")

        fields = {"actor": actor, "content": str(content), "run_id": str(run_id)}
        if attachments is not None:
            fields["attachments"] = attachments
        if source is not None:
            fields["source"] = dict(source)
        return self._append_entry(identifier, fields)

    def bind_workspace_sources(self, binding):
        def mutate(session):
            operation_id = binding["operation_id"]
            binding_event = f"workspace-bind:{operation_id}"
            timeline = session["timeline"]
            if any(item["message_id"] == binding_event for item in timeline):
                return session
            session["workspace_binding"] = binding
            for item in binding["source_messages"]:
                source_id = item["message_id"]
                digest = hashlib.sha256(f"{binding['workspace_session_id']}:{source_id}".encode()).hexdigest()
                if any(entry["message_id"] == f"workspace-reference:{digest}" for entry in timeline):
                    continue
                timeline.append({"message_id": f"workspace-reference:{digest}", "actor": "user",
                    "event": "workspace_reference", "run_id": "", "content": item["content"],
                    "created_at": item["created_at"], "attachments": item["attachments"],
                    "source": {"scope": "workspace", "workspace_session_id": binding["workspace_session_id"],
                               "message_id": source_id, "sequence": item["sequence"], "operation_id": operation_id}})
            timeline.append({"message_id": binding_event, "actor": "system", "event": "workspace_project_bound",
                             "content": "Workspace requirements are available in this project conversation.",
                             "run_id": "", "created_at": _now()})
            return session
        return self._mutate(mutate)

    def initialize_context(self, mode_hint: dict[str, object]) -> dict[str, object]:
        mode = str(mode_hint.get("mode", "unconfirmed"))
        if mode not in {"new_project", "existing_project", "unconfirmed"}:
            raise ValueError("Project mode hint is invalid")

        def mutate(session: dict[str, object]) -> dict[str, object]:
            if session["timeline"]:
                return session
            return {**session, **initial_task_assistant_session(self.project_key, mode_hint, created_at=_now())}

        return self._mutate(mutate)

    def append_event(
        self,
        message_id: str,
        event: str,
        *,
        actor: str = "task_assistant",
        run_id: str = "",
        content: str = "",
        details: dict[str, object] | None = None,
        update_session: Callable[[dict], dict] | None = None,
    ) -> dict[str, object]:
        """Commit the event and its optional session update in the same write."""
        identifier = str(message_id).strip()
        event_name = str(event).strip()
        if not identifier or not event_name or actor not in {"task_assistant", "system"}:
            raise ValueError("Task Assistant event is invalid")
        return self._append_entry(identifier, {
            "actor": actor, "event": event_name, "content": str(content),
            "run_id": str(run_id), "details": dict(details or {}),
        }, update_session=update_session)

    def _append_entry(self, identifier: str, fields: dict[str, object], *, update_session=None) -> dict[str, object]:
        def mutate(session: dict[str, object]) -> dict[str, object]:
            if update_session is not None:
                session = update_session(session)
            timeline = list(session["timeline"])
            existing = next((item for item in timeline if item.get("message_id") == identifier), None)
            if existing is not None:
                if all(existing.get(key) == value for key, value in fields.items()):
                    return session
                raise ValueError("message_id is already used with different content")
            timeline.append({"message_id": identifier, **fields, "created_at": _now()})
            session["timeline"] = timeline
            return session

        return self._mutate(mutate)

    def set_attention(self, attention: dict[str, object] | None) -> dict[str, object]:
        return self._mutate(lambda session: {**session, "attention_request": attention})

    def propose_team_decision(
        self,
        *,
        commands: list[dict[str, object]],
        reason: str,
        source_message_id: str,
        expected_team_revision: int | None = None,
        preview: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Record a Manager-proposed team decision awaiting user approval.

        The proposal itself mutates no team state; the control plane executes
        only after the user confirms.
        """
        cleaned_commands = [dict(item) for item in commands if isinstance(item, dict)]
        if not cleaned_commands:
            raise ValueError("Team decision proposal requires at least one command")

        def mutate(session: dict[str, object]) -> dict[str, object]:
            return {
                **session,
                "pending_team_decision": {
                    "id": uuid4().hex,
                    "commands": cleaned_commands,
                    "reason": str(reason),
                    "source_message_id": str(source_message_id),
                    "expected_team_revision": expected_team_revision,
                    "preview": preview,
                    "status": "pending",
                    "created_at": _now(),
                },
            }

        return self._mutate(mutate)

    def take_pending_team_decision(self, proposal_id: str) -> dict[str, object]:
        """Pop the pending team decision after it was applied or dismissed."""

        def mutate(session: dict[str, object]) -> dict[str, object]:
            pending = dict(session.get("pending_team_decision") or {})
            if pending.get("id") != str(proposal_id) or pending.get("status") not in {"pending", "failed"}:
                raise ValueError("Team decision proposal is unavailable")
            session["pending_team_decision"] = None
            return session

        return self._mutate(mutate)

    def set_pending_team_decision_status(self, proposal_id: str, status: str) -> dict[str, object]:
        def mutate(session: dict[str, object]) -> dict[str, object]:
            pending = dict(session.get("pending_team_decision") or {})
            if pending.get("id") != str(proposal_id):
                raise ValueError("Team decision proposal is unavailable")
            pending["status"] = str(status)
            session["pending_team_decision"] = pending
            return session

        return self._mutate(mutate)

    def propose_task(self, source_message_ids: list[str], exact_request: str) -> dict[str, object]:
        request = str(exact_request)
        if not request.strip() or not source_message_ids:
            raise ValueError("Task proposal requires source messages and exact request")

        def mutate(session: dict[str, object]) -> dict[str, object]:
            known_ids = {str(item.get("message_id")) for item in session["timeline"]}
            if any(str(identifier) not in known_ids for identifier in source_message_ids):
                raise ValueError("Task proposal references an unknown message")
            return {
                **session,
                "proposed_task": {
                    "id": uuid4().hex,
                    "source_message_ids": [str(item) for item in source_message_ids],
                    "exact_request": request,
                    "revision": 1,
                    "status": "draft",
                    "confirmed": False,
                    "run_id": "",
                },
                "status": "waiting_for_human",
            }

        return self._mutate(mutate)

    def revise_task(self, proposal_id: str, exact_request: str, *, expected_revision=None, source_message_ids=None) -> dict[str, object]:
        request = str(exact_request)
        if not request.strip():
            raise ValueError("Task proposal request must not be blank")

        def mutate(session: dict[str, object]) -> dict[str, object]:
            proposal = dict(session.get("proposed_task") or {})
            if proposal.get("id") != proposal_id or proposal.get("confirmed") or proposal.get("status") == "cancelled":
                raise ValueError("Task proposal is unavailable")
            if expected_revision is not None and (type(expected_revision) is not int or proposal.get("revision") != expected_revision):
                raise ValueError("Task proposal changed. Reload the latest draft.")
            if source_message_ids is not None:
                known = {item.get("message_id") for item in session["timeline"] if item.get("actor") == "user"}
                if not source_message_ids or any(item not in known for item in source_message_ids):
                    raise ValueError("Task proposal references an unknown user message")
                proposal["source_message_ids"] = list(source_message_ids)
            proposal["exact_request"] = request
            proposal.pop("needs_clarification", None)
            for field in ("project_task_id", "project_task_digest", "source_event_id"):
                proposal.pop(field, None)
            if proposal.get("source") == "manager_project_iteration":
                proposal["source"] = "human_edited"
            proposal["revision"] = int(proposal.get("revision", 0)) + 1
            session["proposed_task"] = proposal
            return session

        return self._mutate(mutate)

    def confirm_task(self, proposal_id: str, *, expected_revision=None,
                     selected_team_revision=_NO_TEAM_CONFIRMATION) -> dict[str, object]:
        def mutate(session: dict[str, object]) -> dict[str, object]:
            proposal = dict(session.get("proposed_task") or {})
            if proposal.get("id") != proposal_id or proposal.get("status") == "cancelled":
                raise ValueError("Task proposal is unavailable")
            if expected_revision is not None and (type(expected_revision) is not int or proposal.get("revision") != expected_revision):
                raise ValueError("Task proposal changed. Reload the latest draft before confirming.")
            if proposal.get("pending_change"):
                raise ValueError("Resolve the pending draft change before confirming.")
            if proposal.get("needs_clarification"):
                raise ValueError("Clarify the task scope and acceptance criteria or edit the draft before confirming.")
            if proposal.get("confirmed"):
                return session
            proposal["confirmed"] = True
            if selected_team_revision is not _NO_TEAM_CONFIRMATION:
                proposal["selected_team_revision"] = selected_team_revision
            session["proposed_task"] = proposal
            session["status"] = "preparing_to_start"
            return session

        return self._mutate(mutate)

    def _mutate(self, operation):
        with self._lock, state_documents.document_lock(self.path):
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_descriptor = os.open(self.lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                fcntl.flock(lock_descriptor, fcntl.LOCK_EX)
                from goodteam_os.project_continuation_notice import append_continuation_notice, project_continuation_notice

                session = self.read()
                previous_notice = project_continuation_notice(session)
                session = operation(session)
                append_continuation_notice(session, previous_notice, created_at=_now())
                from goodteam_os.context_continuity import compact_conversation

                # Derived and persisted under the same atomic write as its
                # exact source timeline. Never discard or rewrite source text.
                session["conversation_continuity"] = compact_conversation(session)
                self._write(session)
                return session
            finally:
                fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
                os.close(lock_descriptor)

    def _write(self, payload: dict[str, object]) -> None:
        if database_configured():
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

    def _empty(self) -> dict[str, object]:
        return {
            "schema_version": SCHEMA_VERSION,
            "project_key": self.project_key,
            "status": "ready",
            "timeline": [],
            "attention_request": None,
            "proposed_task": None,
            "pending_team_decision": None,
            "project_mode_hint": None,
            "suggestions": [],
            "workspace_binding": None,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _opening_presentation(mode: str) -> tuple[str, tuple[str, ...]]:
    if mode == "existing_project":
        return "welcome_existing_project", (
            "understand-project",
            "find-priorities",
            "implement-feature",
            "fix-problem",
        )
    if mode == "new_project":
        return "welcome_new_project", (
            "clarify-idea",
            "draft-plan",
            "create-foundation",
            "custom-request",
        )
    return "welcome_ambiguous_project", ("custom-request",)


def initial_task_assistant_session(
    project_key: str,
    mode_hint: dict[str, object],
    *,
    created_at: str = "",
) -> dict[str, object]:
    key = normalize_project_key(project_key)
    mode = str(mode_hint.get("mode", "unconfirmed"))
    event, suggestions = _opening_presentation(mode)
    return {
        "schema_version": SCHEMA_VERSION,
        "project_key": key,
        "status": "onboarding",
        "timeline": [
            {
                "message_id": f"welcome:{key}",
                "actor": "task_assistant",
                "event": event,
                "content": "",
                "run_id": "",
                "created_at": created_at,
            }
        ],
        "attention_request": None,
        "proposed_task": None,
        "pending_team_decision": None,
        "project_mode_hint": dict(mode_hint),
        "suggestions": [{"id": item} for item in suggestions],
        "workspace_binding": None,
    }
