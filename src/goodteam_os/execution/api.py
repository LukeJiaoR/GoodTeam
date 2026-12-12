"""Read historical executions without admitting independent Work or publishing evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from goodteam_os.execution.github import GitHubExecutionBindingStore
from goodteam_os.execution.ledger import ExecutionLedger
from goodteam_os.execution.review_workbench_contract import json_ready
from goodteam_os.workers import WorkerJobStore


class ExecutionAPI:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)
        self.ledger_store = ExecutionLedger(self.project_root)

    def replay(self, execution_id: str) -> dict[str, Any]:
        run = self.ledger_store.read_run(execution_id)
        if run is None:
            raise ValueError(f"Execution run not found: {execution_id}")

        task = self.ledger_store.read_task(execution_id)
        events = self.ledger_store.read_events(execution_id)
        jobs = WorkerJobStore(self.project_root).list_jobs()
        binding = GitHubExecutionBindingStore(self.project_root).read_binding(execution_id)
        return json_ready({
            "status": "ok",
            "execution_id": execution_id,
            "task": task.to_dict() if task is not None else None,
            "run": run.to_dict(),
            "events": [event.to_dict() for event in events],
            "worker_job": next((job for job in jobs if job.get("id") == run.worker_job_id), None),
            "worker_jobs": [job for job in jobs if job.get("run_id") == execution_id],
            **({"binding": binding.to_dict()} if binding is not None else {}),
        })

    def get_review_workbench(self, execution_id: str) -> dict[str, Any]:
        from goodteam_os.execution.review_workbench import ReviewWorkbenchService

        return ReviewWorkbenchService(self.project_root).get_review(execution_id)
