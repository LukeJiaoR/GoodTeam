from __future__ import annotations

from pathlib import Path
from typing import Any

from goodteam_os.execution.evidence_manifest import build_evidence_manifest
from goodteam_os.execution.ledger import ExecutionLedger
from goodteam_os.execution.review_workbench_contract import (
    REVIEW_WORKBENCH_SCHEMA_VERSION,
    json_ready,
)
from goodteam_os.execution.review_workbench_diff import diff_surface
from goodteam_os.execution.review_workbench_rationale_mapping import (
    map_changed_files_to_rationale,
)
from goodteam_os.execution.review_workbench_report import retained_report
from goodteam_os.execution.review_workbench_surfaces import (
    latest_review_decision,
    rationale_surface,
    warnings_surface,
    worker_job,
    worker_job_id,
    task_surface,
)
from goodteam_os.execution.sandbox_surface import sandbox_surface
from goodteam_os.workers import WorkerJobStore


class ReviewWorkbenchService:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)
        self.ledger = ExecutionLedger(self.project_root)
        self.worker_store = WorkerJobStore(self.project_root)

    def get_review(self, execution_id: str) -> dict[str, Any]:
        replay = self.ledger.replay(execution_id)
        evidence = build_evidence_manifest(self.project_root, replay)
        events = replay["events"]
        run = replay["run"]
        job = worker_job(self.worker_store, worker_job_id(run, events))
        diff = diff_surface(self.project_root, execution_id, events)
        rationale = rationale_surface(
            task=replay["task"],
            run=run,
            events=events,
            worker_job=job,
            worker_root=self.worker_store.root,
        )
        diff = map_changed_files_to_rationale(self.project_root, diff, rationale)
        workbench = {
            "schema_version": REVIEW_WORKBENCH_SCHEMA_VERSION,
            "execution_id": execution_id,
            "task": task_surface(replay["task"], evidence),
            "task_contract": dict(evidence.get("task_contract", {})),
            "runtime_policy": dict(evidence.get("runtime_policy", {})),
            "github_broker_status": dict(evidence.get("github_broker_status", {})),
            "execution_replay_graph": dict(evidence.get("execution_replay_graph", {})),
            "source_issue": str(evidence.get("source_issue", "")),
            "pr": dict(evidence.get("pr", {})),
            "diff": diff,
            "rationale": rationale,
            "evidence": evidence,
            "candidate_review_report": retained_report(self.project_root, execution_id,
                                                        evidence.get("candidate_validation", {})),
            "memory_refs": list(evidence.get("memory_provenance_refs", [])),
            "memory_provenance_integrity": dict(
                evidence.get("memory_provenance_integrity", {})
            ),
            "reviewer_decision": latest_review_decision(events),
            "status": str(evidence.get("final_status", "")),
            "warnings": warnings_surface(evidence, diff, rationale),
            "sandbox": sandbox_surface(self.project_root, execution_id, events, worker_job=job),
        }
        return json_ready(workbench)
