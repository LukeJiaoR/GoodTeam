from __future__ import annotations

from typing import Any

def runtime_policy_from_events(events: list[Any]) -> dict[str, Any] | None:
    for event in events:
        payload = getattr(event, "payload", {})
        if not isinstance(payload, dict):
            continue
        policy = payload.get("runtime_policy")
        if not isinstance(policy, dict):
            continue
        if policy.get("schema_version") == "runtime_policy.v1":
            return dict(policy)
    return None


def runtime_policy_fallback_manifest() -> dict[str, Any]:
    return {
        "available": False,
        "schema_version": "",
        "task_contract": {},
        "worker_backend": {},
        "external_invocation": {},
        "sandbox": {},
        "path_scope": {},
        "verification": {},
        "operator_flags": {},
        "sources": [],
        "warnings": [],
        "fallback_warning": {
            "code": "runtime_policy_missing",
            "message": "Legacy execution has no persisted runtime_policy.v1 preflight data.",
        },
    }


def runtime_policy_manifest(events: list[Any]) -> dict[str, Any]:
    policy = runtime_policy_from_events(events)
    if policy is None:
        return runtime_policy_fallback_manifest()
    return {
        "available": True,
        "schema_version": str(policy.get("schema_version", "")),
        "task_contract": dict(policy.get("task_contract", {})),
        "worker_backend": dict(policy.get("worker_backend", {})),
        "external_invocation": dict(policy.get("external_invocation", {})),
        "sandbox": dict(policy.get("sandbox", {})),
        "path_scope": dict(policy.get("path_scope", {})),
        "verification": dict(policy.get("verification", {})),
        "operator_flags": dict(policy.get("operator_flags", {})),
        "sources": list(policy.get("sources", [])),
        "warnings": list(policy.get("warnings", [])),
        "fallback_warning": {},
    }
