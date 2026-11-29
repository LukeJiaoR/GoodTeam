from __future__ import annotations

import json

import pytest

import goodteam_os.cli as cli
from goodteam_os.execution import (
    ExecutionOrchestrator,
    GitHubBinding,
    GitHubIssueNotFound,
    GitHubIssueSnapshot,
)


class FakeGitHubClient:
    def __init__(self):
        self.issues = {("lukejiaor/goodteam", 230): _snapshot()}
        self.created_prs: list[dict[str, object]] = []

    def fetch_issue(self, repo: str, issue_number: int) -> GitHubIssueSnapshot:
        try:
            return self.issues[(repo.strip().lower(), issue_number)]
        except KeyError as exc:
            raise GitHubIssueNotFound(repo, issue_number) from exc

    def create_or_update_branch(self, **kwargs) -> dict[str, object]:
        return dict(kwargs)

    def commit_files(self, **kwargs) -> dict[str, object]:
        return dict(kwargs)

    def create_pr(self, **kwargs) -> GitHubBinding:
        self.created_prs.append(dict(kwargs))
        return GitHubBinding(
            repo=str(kwargs["repo"]),
            issue_number=int(kwargs["issue_number"]),
            pr_number=230,
            branch_name=str(kwargs["branch_name"]),
            execution_id=str(kwargs["execution_id"]),
        )

    def fetch_checks(self, repo: str, ref: str) -> dict[str, object]:
        return {"check_runs": [{"status": "completed", "conclusion": "success"}]}


def _snapshot() -> GitHubIssueSnapshot:
    return GitHubIssueSnapshot(
        repo="LukeJiaoR/GoodTeam",
        issue_number=230,
        title="P0-1F: Execution CLI/API Surface and E2E Test Contract",
        body="Expose the execution loop through stable CLI and local API surfaces.",
        url="https://github.com/LukeJiaoR/GoodTeam/issues/230",
        labels=["p0", "execution"],
    )


def test_execution_cli_replays_history_as_json_without_writing(tmp_path, capsys):
    client = FakeGitHubClient()

    run = ExecutionOrchestrator(tmp_path, client).intake_github_issue(
        repo="LukeJiaoR/GoodTeam", issue_number=230, adapter="fake"
    )
    execution_id = run.execution_id

    from goodteam_os.execution.api import ExecutionAPI
    built = ExecutionAPI(tmp_path, github_client=client).run_execution(execution_id)
    assert built["run"]["status"] == "succeeded" and "worker_job" in built
    assert "candidate_delivery" not in built

    from goodteam_os.execution.ledger import ExecutionLedger

    ledger = ExecutionLedger(tmp_path)
    before = ledger.read_events(execution_id)
    assert cli.main(["execution", "replay", "--execution-id", execution_id, "--project-root", str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["execution_id"] == execution_id
    assert payload["events"]
    assert ledger.read_events(execution_id) == before


def test_execution_cli_has_no_legacy_write_commands(capsys):
    parser = cli.build_parser()
    for command in ("pr", "ci", "record-review-decision", "start-correction-loop", "stop-correction-loop",
                    "prepare-correction-worker", "run-correction-worker", "validate-candidate",
                    "continue-automatic-review", "stop-automatic-review"):
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["execution", command])
        assert exc_info.value.code == 2
        assert f"invalid choice: {command!r}" in capsys.readouterr().err


def test_execution_cli_missing_required_args_returns_parser_error(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["execution", "replay", "--project-root", str(tmp_path)])

    assert exc_info.value.code == 2


def test_approved_batch_quality_keeps_the_existing_runtime_authorities(tmp_path, monkeypatch):
    from goodteam_os import project_iteration_quality, web
    from goodteam_os.execution import correction_native
    from goodteam_os.skills import codex_runtime

    review, correction = object(), object()
    observed = {}
    monkeypatch.setattr(codex_runtime, "review_worker_kwargs",
                        lambda value: {"codex_review_admission": value} if value is not None else {})
    monkeypatch.setattr(correction_native, "correction_worker_kwargs",
                        lambda value: {"codex_correction_admission": value} if value is not None else {})
    monkeypatch.setattr(web, "_project_target_and_root", lambda workspace, key: (key, {}, tmp_path))

    def advance(**kwargs):
        observed.update(kwargs)
        return {"status": "observed"}

    monkeypatch.setattr(project_iteration_quality, "advance_project_batch_quality", advance)
    base = ["--workspace", str(tmp_path), "--project-key", "DEMO", "--run-id", "batch-1"]
    authorities = dict(codex_review_admission=review, codex_correction_admission=correction)
    digest = "a" * 64
    assert cli.main(["batch-quality", "advance", *base, "--expected-input-digest", digest], **authorities) == 0
    assert observed == {
        "workspace": tmp_path, "root": tmp_path, "project_key": "DEMO", "run_id": "batch-1",
        "confirmed": True, "expected_input_digest": digest, "billing_acknowledged": False, **authorities,
    }
    with pytest.raises(ValueError, match="batch-quality advance"):
        cli.main(["batch-quality", "status", *base], **authorities)
