"""[INPUT]: 项目标识与配置中的仓库路径。
[OUTPUT]: 解析项目运行根目录和项目身份，按优先级发现目录。
[POS]: 项目配置、会话与批次共用的运行定位。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from collections.abc import Iterable
from pathlib import Path


def resolve_project_runtime_root(repos: dict[object, object]) -> Path | None:
    roots = [
        Path(str(value))
        for value in repos.values()
        if value and Path(str(value)).is_dir()
    ]
    if not roots:
        return None
    parents = {root.parent for root in roots}
    if len(roots) > 1 and len(parents) == 1:
        return next(iter(parents))
    return roots[0]


def distinct_project_directories(candidates: Iterable[Path]) -> list[Path]:
    """Keep the first spelling of each resolved directory in search order."""
    directories = {}
    for candidate in candidates:
        try:
            directories.setdefault(candidate.resolve(), candidate)
        except OSError:
            continue
    return list(directories.values())


def normalize_project_key(value: str) -> str:
    key = "".join(char.upper() if char.isalnum() else "-" for char in value.strip())
    key = "-".join(part for part in key.split("-") if part)
    if not key:
        raise ValueError("Project key is required.")
    return key
