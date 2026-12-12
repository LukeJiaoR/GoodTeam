from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

from goodteam_os.execution.models import ExecutionRun, ExecutionTask, LedgerEvent
from goodteam_os import state_documents
from goodteam_os.database import database_configured


_JsonModelT = TypeVar("_JsonModelT", ExecutionTask, ExecutionRun)


class ExecutionLedger:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)
        self.executions_root = self.project_root / ".goodteam" / "executions"
        state_documents.ensure_storage_config(self.executions_root / "entry")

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
        if not execution_id or execution_id in {".", ".."} or any(char in execution_id for char in "/\\\x00"):
            raise ValueError("Invalid execution ID")
        return self.executions_root / execution_id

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
