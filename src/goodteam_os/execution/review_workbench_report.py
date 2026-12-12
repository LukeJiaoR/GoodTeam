"""[INPUT]: 候选验证收据、Worker 作业与 Reviewer 报告。
[OUTPUT]: 提供历史 Review Workbench 的报告投影。
[POS]: 将已保存的审查结果绑定到当前候选提交。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from goodteam_os.memory_storage import role_lock
from goodteam_os.skills.review_results import ReviewResultStore
from goodteam_os.workers import WorkerJobStore

from .candidate_probe import probe_candidate
from .candidate_validation import CandidateValidationService


def retained_report(project_root, execution_id, displayed):
    unavailable = {"available": False, "reason": "report_unavailable"}
    if displayed.get("review_status") != "machine_recorded":
        return {**unavailable, "reason": "machine_review_missing"}
    if not displayed.get("available") or displayed.get("check_status") not in {"passed", "failed"}:
        return {**unavailable, "reason": "candidate_not_current"}
    try:
        service = CandidateValidationService(project_root)
        snapshot = service._snapshot(execution_id)
        with role_lock(service._root(execution_id), create=False):
            current = service._current(snapshot)
            if (current is None or current[1] != displayed.get("receipt")
                    or current[2] != displayed.get("review")
                    or current[1]["candidate"] != displayed.get("candidate")):
                return {**unavailable, "reason": "displayed_review_changed"}
            plan, result, review = current
            if review is None or review.get("schema_version") != "candidate_machine_review.v1":
                return {**unavailable, "reason": "machine_review_missing"}
            root = service.source_root(snapshot, plan["request"])
            probe_candidate(root, result["candidate"]["head_sha"])
            provenance = review["provenance"]
            detail = ReviewResultStore(WorkerJobStore(project_root), review["reviewer"]).detail(
                expected_task_context=provenance["task_skill_context"], include_report=True)
            if (detail.get("status") != "received" or not detail.get("report_available")
                    or any(detail.get(key) != item for key, item in provenance.items())):
                return unavailable
            # Do not join a report read to a newer check or source observation.
            if service._current(snapshot) != current:
                return {**unavailable, "reason": "displayed_review_changed"}
            probe_candidate(root, result["candidate"]["head_sha"])
            return {"available": True, "reason": "", "report": detail["report"],
                    "validation_receipt_id": result["receipt_id"], "review_receipt_id": review["receipt_id"],
                    "reviewer_job_id": review["reviewer"], "base_sha": review["base_sha"],
                    "head_sha": result["candidate"]["head_sha"], "decision": review["decision"],
                    "report_digest": provenance["report_digest"],
                    "runtime_verification": provenance["runtime_verification"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # Never expose exception text, private prompts, paths, or raw logs.
        return unavailable
