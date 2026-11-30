from __future__ import annotations

from typing import Any

from goodteam_os.execution.execution_replay_graph_utils import (
    WARNING_MESSAGES,
    dict_items,
    dict_value,
    event_payload,
    events_for,
    first_event_payload_value,
    latest_event,
    surface_source_event,
    warning_code,
)


def build_replay_graph_nodes(
    manifest: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    context = _NodeContext(manifest)
    context.build()
    return list(context.nodes.values()), list(context.warnings.values())


class _NodeContext:
    def __init__(self, manifest: dict[str, Any]):
        self.manifest = manifest
        self.broker = dict_value(manifest.get("github_broker_status"))
        self.events = dict_items(manifest.get("ledger_events"))
        self.nodes: dict[str, dict[str, Any]] = {}
        self.warnings: dict[str, dict[str, str]] = {}

    def build(self) -> None:
        intake = latest_event(self.events, "intake_created")
        issue_ref = str(self.manifest.get("source_issue", ""))
        if intake or issue_ref:
            self._node("intake", "Intake", "recorded", intake, {
                "source_issue": issue_ref,
                "source": dict_value(self.manifest.get("source")),
            })
        self._add_surface("task_contract", "Task contract")
        self._add_surface("runtime_policy", "Runtime policy")
        self._add_worker_job()
        self._add_event_nodes("sandbox_created", "Sandbox created")
        self._add_artifacts()
        self._add_event_nodes("sandbox_destroyed", "Sandbox destroyed")
        self._add_pr()
        self._add_observations("ci", "CI")
        self._add_observations("review", "Review")
        self._add_surface("broker_status", "Broker status", key="github_broker_status")
        self._add_outcomes()
        reason = str(self.manifest.get("incomplete_reason", "")).strip()
        if reason:
            self._warn(warning_code(reason), message=reason)

    def _node(
        self,
        kind: str,
        label: str,
        status: str,
        event: dict[str, Any] | None,
        data: dict[str, Any],
        *,
        index: int = 1,
        node_id: str = "",
        warnings: list[dict[str, str]] | None = None,
    ) -> None:
        if index > 1:
            node_id = f"{kind}:{index}"
            label = f"{label} {index}"
        node_id = node_id or kind
        if node_id in self.nodes:
            return
        event_id = str(event.get("event_id", "")) if event else ""
        self.nodes[node_id] = {
            "id": node_id,
            "type": kind,
            "label": label,
            "status": status,
            "occurred_at": str(event.get("created_at", "")) if event else "",
            "refs": {
                "ledger_event_ids": [event_id] if event_id else [],
                "transitions": [str(event_payload(event).get("transition", ""))] if event else [],
            },
            "data": data,
            "warnings": warnings or [],
        }

    def _warn(self, code: str, *, after: str = "", message: str = "") -> None:
        if code in self.warnings:
            return
        warning = {"code": code, "message": message or WARNING_MESSAGES.get(code, code)}
        self.warnings[code] = warning
        self._node(
            "warning", f"Warning: {code}", "warning", None, {**warning, "after": after},
            node_id=f"warning:{code}",
        )

    def _add_surface(self, kind: str, label: str, *, key: str = "") -> None:
        surface = dict_value(self.manifest.get(key or kind))
        available = bool(surface.get("available"))
        missing_code = f"{kind}_missing"
        self._node(
            kind, label, "available" if available else "missing", surface_source_event(surface, self.events),
            {"schema_version": str(surface.get("schema_version", "")), "available": available},
            warnings=[] if available else [{"code": missing_code, "message": missing_code}],
        )
        if not available:
            self._warn(missing_code, after=kind)

    def _add_worker_job(self) -> None:
        event = latest_event(self.events, "worker_job_created")
        job_id = first_event_payload_value(self.events, "worker_job_id")
        if event or job_id:
            payload = event_payload(event)
            self._node("worker_job", "Worker job", "created", event, {
                "worker_job_id": job_id,
                "adapter": payload.get("adapter", ""),
                "role": payload.get("role", ""),
            })

    def _add_event_nodes(self, kind: str, label: str) -> None:
        for index, event in enumerate(events_for(self.events, kind), start=1):
            self._node(kind, label, "recorded", event, event_payload(event), index=index)

    def _add_artifacts(self) -> None:
        recorded = 0
        for event in self.events:
            payload = event_payload(event)
            transition = str(payload.get("transition", ""))
            if transition not in {"execution_completed", "diff_artifact_persisted"}:
                continue
            path = str(payload.get("result_path") or payload.get("artifact_path") or "").strip()
            if path:
                recorded += 1
                self._node("artifact", "Artifact", "recorded", event, {
                    "path": path,
                    "kind": "pr_diff" if transition == "diff_artifact_persisted" else "worker_result",
                    "transition": transition,
                }, index=recorded)
        if recorded:
            return
        expected = dict_items(dict_value(self.manifest.get("task_contract")).get("expected_artifacts"))
        for index, artifact in enumerate(expected, start=1):
            self._node("artifact", "Expected artifact", "expected", None, {
                "name": str(artifact.get("name", "")),
                "kind": str(artifact.get("kind", "")),
                "path": str(artifact.get("path", "")),
                "required": bool(artifact.get("required", False)),
            }, index=index)

    def _add_pr(self) -> None:
        pr = dict_value(self.manifest.get("pr"))
        broker_pr = dict_value(self.broker.get("pr"))
        number = pr.get("number") if pr.get("number") is not None else broker_pr.get("number")
        if number is None:
            return
        state = str(broker_pr.get("state") or "recorded")
        event = latest_event(self.events, "pr_opened")
        self._node("pr", "Pull request", state, event, {
            "ref": pr.get("ref", ""),
            "number": number,
            "branch_name": pr.get("branch_name") or broker_pr.get("branch", ""),
            "commit_sha": pr.get("commit_sha") or broker_pr.get("commit_sha", ""),
        })

    def _add_observations(self, kind: str, label: str) -> None:
        observations = dict_items(self.manifest.get(f"{kind}_observations"))
        broker = dict_value(self.broker.get(kind))
        if not observations and not broker:
            return
        summary = dict_value(self.manifest.get(f"{kind}_summary"))
        if kind == "ci":
            status = broker.get("observed_state") or summary.get("state")
            event = latest_event(self.events, "ci_observed")
        else:
            status = broker.get("state")
            event = latest_event(self.events, "review_recorded") or latest_event(self.events, "pr_comment_recorded")
        self._node(kind, label, str(status or "unknown"), event, {"summary": summary, "observations": observations})

    def _add_outcomes(self) -> None:
        merge = dict_value(self.manifest.get("merge_summary"))
        if merge.get("merged"):
            self._node("merge", "Merge", "merged", latest_event(self.events, "merge_completed"), merge)
        provenance = latest_event(self.events, "provenance_written")
        if provenance is not None:
            self._node("finalize", "Finalize provenance", "recorded", provenance, event_payload(provenance))
        refs = dict_items(self.manifest.get("memory_provenance_refs"))
        if refs:
            self._node("memory", "Memory provenance", "complete", provenance, {
                "refs": refs,
                "integrity": dict_value(self.manifest.get("memory_provenance_integrity")),
            })
        decision = latest_event(self.events, "review_decision_recorded")
        if decision is not None:
            payload = event_payload(decision)
            status = str(payload.get("decision", "recorded"))
            self._node("reviewer_decision", "Reviewer decision", status, decision, payload)
