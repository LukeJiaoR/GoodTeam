from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from goodteam_os.execution.models import GitHubBinding


@dataclass(frozen=True)
class GitHubIssueSnapshot:
    repo: str
    issue_number: int
    title: str
    body: str | None
    url: str
    labels: list[str]
    comments: list[dict[str, Any]] | None = None
    updated_at: str = ""
    default_branch: str = "main"
    references: list[str] | None = None

    def __post_init__(self) -> None:
        _normalize_repo(self.repo)
        _validate_issue_number(self.issue_number)
        _validate_non_empty_string(self.title, "title")
        _validate_non_empty_string(self.url, "url")
        if self.body is not None and not isinstance(self.body, str):
            raise ValueError("body must be a string or None")
        if not isinstance(self.labels, list) or not all(isinstance(label, str) for label in self.labels):
            raise ValueError("labels must be a list[str]")

        object.__setattr__(self, "body", self.body or "")
        object.__setattr__(self, "labels", list(self.labels))
        object.__setattr__(self, "comments", [dict(item) for item in (self.comments or [])])
        object.__setattr__(self, "updated_at", str(self.updated_at or ""))
        object.__setattr__(self, "default_branch", str(self.default_branch or "main"))
        object.__setattr__(self, "references", [str(item) for item in (self.references or [])])


class GitHubIssueError(RuntimeError):
    pass


class GitHubIssueNotFound(GitHubIssueError):
    def __init__(self, repo: str, issue_number: int):
        super().__init__(f"GitHub issue not found: {repo}#{issue_number}")


class GitHubIssueClosed(GitHubIssueError):
    def __init__(self, repo: str, issue_number: int):
        super().__init__(f"GitHub issue is closed: {repo}#{issue_number}")


class GitHubExecutionBindingStore:
    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)
        self.executions_root = self.project_root / ".goodteam" / "executions"

    def read_binding(self, execution_id: str) -> GitHubBinding | None:
        _validate_non_empty_string(execution_id, "execution_id")
        path = self.executions_root / execution_id / "bindings.json"
        if not path.exists():
            return None
        return self._read_binding(path)

    @staticmethod
    def _read_binding(path: Path) -> GitHubBinding:
        try:
            binding = GitHubBinding.from_json(path.read_text(encoding="utf-8"))
            _validate_binding(binding)
            return binding
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Malformed GitHub binding at {path}: {exc}") from exc


def _validate_binding(binding: GitHubBinding) -> None:
    _normalize_repo(binding.repo)
    _validate_issue_number(binding.issue_number)
    if binding.pr_number is not None:
        _validate_issue_number(binding.pr_number)
    _validate_non_empty_string(binding.branch_name, "branch_name")
    _validate_non_empty_string(binding.execution_id, "execution_id")


def _normalize_repo(repo: str) -> str:
    return _validate_non_empty_string(repo, "repo").lower()


def _validate_non_empty_string(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty")
    return normalized


def _validate_issue_number(issue_number: int) -> int:
    if not isinstance(issue_number, int) or isinstance(issue_number, bool) or issue_number <= 0:
        raise ValueError("issue_number must be a positive int")
    return issue_number
