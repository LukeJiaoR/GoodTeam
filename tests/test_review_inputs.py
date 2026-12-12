"""The tool-free local Reviewer still receives the complete inline input."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from goodteam_os.skills.codex_local import ADAPTER
from goodteam_os.skills.review_execution import _input


def test_text_only_review_preserves_inline_sources_and_original_contract():
    base = "Exact task: review the approved change; keep the existing scope.\n"
    private = {"original_job_input": {"files": {"review_prompt_base.md": base},
                                      "operator_path": "/private/operator-only"},
               "required": [], "catalog": []}
    provider = SimpleNamespace(private_input=lambda _ref: deepcopy(private),
                               limits=SimpleNamespace(max_input_bytes=1024 * 1024))
    record = {"runtime_session": {"adapter_version": ADAPTER},
              "target": {"kind": "git_change", "base_sha": "a" * 40, "head_sha": "b" * 40},
              "sources": {"base/src/main.py": "value = '旧值'\n", "head/src/main.py": "value = '新值'\n"}}
    prompt, _private = _input(provider, {}, record)
    text = prompt.decode("utf-8")
    inline = json.loads(text.split("# Captured sources (logical names; files under sources/ for Git targets)\n", 1)[1]
                        .split("\n# Result channel contract", 1)[0])
    assert inline == record["sources"]
    assert text.startswith(base)
    assert record["target"]["base_sha"] in text and record["target"]["head_sha"] in text
    assert "/private/operator-only" not in text


def test_retained_reviewer_stop_blocks_launch_and_late_result(tmp_path):
    from goodteam_os.service import task_input_state_dir
    from goodteam_os.skills.content import SkillContextProvider, _bytes
    from goodteam_os.skills.models import SkillConflict, SkillError, content_digest
    from goodteam_os.skills.review_cancel import CANCEL_SCHEMA, check_cancellation
    from goodteam_os.skills.review_capture import CapturedReviewTurn
    from goodteam_os.skills.review_results import ReviewResultStore, _replace
    from goodteam_os.skills.task_locks import TaskSkillIdentity
    from goodteam_os.skills.task_start import capture_task_start
    from goodteam_os.team_control_plane import ensure_team_state
    from goodteam_os.workers import WorkerJobStore
    from test_role_skill_input import FixtureAuthority

    root = tmp_path / "source"
    root.mkdir()
    config = tmp_path / "projects/demo.local.yaml"
    config.parent.mkdir()
    config.write_text(f"key: DEMO\nrepos:\n  root: {root}\n")
    ensure_team_state(tmp_path, "DEMO", config)
    task = TaskSkillIdentity("direct_task", "DEMO", "original-review")
    task_context = capture_task_start(workspace=tmp_path, project_key="DEMO", worker_root=root,
        task=task, command_key="review-confirmation", confirmed_input={"fixture": "historical"},
        subjects=("role:code_review",), protocol_only_review=True)

    candidate = root / "candidate.md"
    candidate.write_text("Original review evidence.\n")
    workers = WorkerJobStore(root)
    job = workers.create_job(run_id=task.logical_id, role="code_review", adapter="codex", model="fixture",
        task="Review the retained candidate.", context="", project_key="DEMO", idempotency_key=task.logical_id,
        execution_policy="read_only", task_skill_context=task_context, skill_subject="role:code_review",
        artifact_key="candidate", artifact_path=str(candidate), artifact_version=content_digest(candidate.read_bytes()))
    provider = SkillContextProvider(workers, job["id"], authority=FixtureAuthority())
    context = provider.prepare("review-" + "a" * 32)
    results = ReviewResultStore(workers, job["id"])
    results.begin(provider, context)
    attempt = results.private_attempt()
    receipt = {"schema_version": CANCEL_SCHEMA, "job_id": job["id"], "requested_at": "2026-09-21T00:00:00+00:00",
               "binding_digest": content_digest(_bytes(attempt)), "snapshot_digest": attempt["snapshot_ref"]["digest"],
               "context_digest": context["digest"]}
    operator = task_input_state_dir()
    with results._store(operator) as fd:
        _replace(fd, "cancel-request.json", receipt)

    assert results.detail()["status"] == "stopping"
    with pytest.raises(SkillError) as stopped:
        check_cancellation(results)
    assert stopped.value.code == "review_cancel_requested"
    with pytest.raises(SkillConflict) as start:
        results.mark_running()
    assert start.value.code == "review_cancel_requested"
    capture = CapturedReviewTurn(b"{}", content_digest(b"fixture transcript"), "test-thread", 1)
    with pytest.raises(SkillConflict) as receive:
        results.receive(capture)
    assert receive.value.code == "review_cancel_requested"

    with results._store(operator) as fd:
        _replace(fd, "cancel-request.json", {**receipt, "context_digest": content_digest(b"different context")})
    with pytest.raises(SkillError) as mismatch:
        check_cancellation(results)
    assert mismatch.value.code == "review_cancel_corrupt"
