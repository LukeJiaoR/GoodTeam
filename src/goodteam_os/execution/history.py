"""CLI and Web readback of previously saved execution records."""
from pathlib import Path
from typing import Any

from goodteam_os.execution.github import GitHubExecutionBindingStore
from goodteam_os.execution.ledger import ExecutionLedger
from goodteam_os.execution.review_workbench import ReviewWorkbenchService
from goodteam_os.execution.review_workbench_contract import Clock, json_ready
from goodteam_os.workers import WorkerJobStore


class ExecutionHistory:
    def __init__(self, project_root: Path, *, clock: Clock | None = None):
        self.project_root = Path(project_root)
        self.clock = clock
        self.ledger_store = ExecutionLedger(self.project_root)
        self.binding_store = GitHubExecutionBindingStore(self.project_root)
        self.worker_store = WorkerJobStore(self.project_root)

    def get_review_workbench(self, execution_id: str) -> dict[str, Any]:
        return ReviewWorkbenchService(
            self.project_root,
            clock=self.clock,
        ).get_review(execution_id)

    def replay(self, execution_id: str) -> dict[str, Any]:
        run = self.ledger_store.read_run(execution_id)
        if run is None:
            raise ValueError(f"Execution run not found: {execution_id}")
        return self._status_payload(execution_id)

    def ledger(self, execution_id: str) -> dict[str, Any]:
        return self.replay(execution_id)

    def _status_payload(
        self,
        execution_id: str,
        *,
        binding: dict[str, Any] | None = None,
        ci: dict[str, Any] | None = None,
        reviews: dict[str, Any] | None = None,
        merge: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        replay = self.ledger_store.replay(execution_id)
        run = replay["run"]
        worker_job = self._worker_job(run.worker_job_id) if run is not None else None
        stored_binding = binding if binding is not None else self._binding(execution_id)
        payload: dict[str, Any] = {
            "status": "ok",
            "execution_id": execution_id,
            "task": json_ready(replay["task"]),
            "run": json_ready(run),
            "events": [json_ready(event) for event in replay["events"]],
            "worker_job": json_ready(worker_job),
            "worker_jobs": json_ready(self._worker_jobs_for_execution(execution_id)),
        }
        if stored_binding is not None:
            payload["binding"] = json_ready(stored_binding)
        if ci is not None:
            payload["ci"] = json_ready(ci)
        if reviews is not None:
            payload["reviews"] = json_ready(reviews)
        if merge is not None:
            payload["merge"] = json_ready(merge)
        return payload

    def _worker_job(self, worker_job_id: str) -> dict[str, Any] | None:
        for job in self.worker_store.list_jobs():
            if job.get("id") == worker_job_id:
                return job
        return None

    def _worker_jobs_for_execution(self, execution_id: str) -> list[dict[str, Any]]:
        return [job for job in self.worker_store.list_jobs() if job.get("run_id") == execution_id]

    def _binding(self, execution_id: str) -> dict[str, Any] | None:
        binding = self.binding_store.read_binding(execution_id)
        return binding.to_dict() if binding is not None else None
