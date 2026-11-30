from __future__ import annotations

import os
import json
from pathlib import Path
from typing import Any, TypeVar

from goodteam_os.execution.idempotency import execution_id_from_task
from goodteam_os.execution.models import ExecutionActor, ExecutionRun, ExecutionTask, LedgerEvent, LedgerEventType
from goodteam_os import state_documents
from goodteam_os.database import database_configured
from goodteam_os.memory_storage import role_lock


_JsonModelT = TypeVar("_JsonModelT", ExecutionTask, ExecutionRun)


class ExecutionLedger:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)
        self.executions_root = self.project_root / ".goodteam" / "executions"
        state_documents.ensure_storage_config(self.executions_root / "entry")

    def create_task(self, task: ExecutionTask) -> Path:
        execution_id = execution_id_from_task(task.task_id)
        path = self._execution_dir(execution_id) / "task.json"
        self._write_json(path, task.to_json())
        return path

    def create_run(self, run: ExecutionRun) -> Path:
        path = self._execution_dir(run.execution_id) / "run.json"
        self._write_json(path, run.to_json())
        return path

    def event_lock(self, execution_id: str):
        if database_configured():
            return state_documents.document_lock(self._execution_dir(execution_id) / "events.jsonl")
        return role_lock(self.project_root.resolve() / ".goodteam" / "executions" / execution_id)

    def record_event(
        self, execution_id: str, task_id: str, *,
        event_type: LedgerEventType, actor: ExecutionActor, payload: dict[str, Any], created_at: str,
        match_fields: tuple[str, ...] = (),
    ) -> tuple[LedgerEvent, bool]:
        """Return the existing observation or allocate and append its number under the execution lock."""
        with self.event_lock(execution_id):
            events = self.read_events(execution_id)
            if match_fields:
                identity = {key: payload[key] for key in match_fields}
                for event in events:
                    if all(event.payload.get(key) == value for key, value in identity.items()):
                        return event, False
            transition = payload.get("transition", event_type.value)
            event = LedgerEvent(
                event_id=f"{execution_id}:{len(events) + 1:04d}:{event_type.value}:{transition}",
                execution_id=execution_id, task_id=task_id, event_type=event_type, actor=actor,
                payload=payload, created_at=created_at,
            )
            self._write_event(event)
            return event, True

    def append_event(self, event: LedgerEvent) -> Path:
        with self.event_lock(event.execution_id):
            return self._write_event(event)

    def _write_event(self, event: LedgerEvent) -> Path:
        path = self._execution_dir(event.execution_id) / "events.jsonl"
        if database_configured():
            state_documents.append_events(path, [json.loads(event.to_json())], storage_root=self.project_root)
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = f"{event.to_json()}\n".encode("utf-8")
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644)
        try:
            self._write_all(fd, payload)
        finally:
            os.close(fd)
        return path

    def read_events(self, execution_id: str) -> list[LedgerEvent]:
        path = self._execution_dir(execution_id) / "events.jsonl"
        if database_configured():
            return [LedgerEvent.from_json(json.dumps(event)) for event in state_documents.read_events(path)]
        if not path.exists():
            return []

        events: list[LedgerEvent] = []
        with path.open(encoding="utf-8") as event_file:
            for line_number, line in enumerate(event_file, start=1):
                events.append(self._parse_event_line(path, line_number, line))
        return events

    def read_task(self, execution_id: str) -> ExecutionTask | None:
        return self._read_json_model(self._execution_dir(execution_id) / "task.json", ExecutionTask)

    def read_run(self, execution_id: str) -> ExecutionRun | None:
        return self._read_json_model(self._execution_dir(execution_id) / "run.json", ExecutionRun)

    def replay(self, execution_id: str) -> dict[str, Any]:
        return {
            "execution_id": execution_id,
            "task": self.read_task(execution_id),
            "run": self.read_run(execution_id),
            "events": self.read_events(execution_id),
        }

    def _execution_dir(self, execution_id: str) -> Path:
        return self.executions_root / execution_id

    def _write_json(self, path: Path, payload: str) -> None:
        if database_configured():
            state_documents.write_json(path, json.loads(payload), storage_root=self.project_root)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")

    @staticmethod
    def _write_all(fd: int, payload: bytes) -> None:
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            view = view[written:]

    @staticmethod
    def _parse_event_line(path: Path, line_number: int, line: str) -> LedgerEvent:
        try:
            return LedgerEvent.from_json(line)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Malformed ledger event at {path}: line {line_number}: {exc}") from exc

    @staticmethod
    def _read_json_model(path: Path, model_type: type[_JsonModelT]) -> _JsonModelT | None:
        if not state_documents.exists(path):
            return None
        return model_type.from_json(json.dumps(state_documents.read_json(path)))
