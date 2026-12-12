"""[INPUT]: 审批范围内的项目根目录及其身份。
[OUTPUT]: Manager 会话使用的仓库根目录概况和 README 摘要。
[POS]: 通过锚定仓库访问读取当前状态。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from pathlib import Path


def repository_overview(root: Path, *, expected_identity: dict | None) -> dict:
    """Read visible root entries and a short README excerpt without walking the tree."""
    from goodteam_os._repository_content_policy import redact_observation_text, reject_sensitive_path
    from goodteam_os.repository_access import AnchoredRepository, DEFAULT_IGNORED_DIRECTORIES, RepositoryAccessError

    with AnchoredRepository(root, expected_identity=expected_identity) as repository:
        entries = repository.list_directory("", max_entries=81)
        names = []
        readmes = {}
        for entry in entries[:80]:
            name = entry.path
            if name.startswith(".") or name in DEFAULT_IGNORED_DIRECTORIES or entry.kind not in {"file", "directory"}:
                continue
            try:
                reject_sensitive_path(name)
            except RepositoryAccessError:
                continue
            names.append(redact_observation_text(name, limit=120)[0] + ("/" if entry.kind == "directory" else ""))
            if entry.kind == "file":
                readmes[name.lower()] = name
        partial = len(entries) > 80 or len(names) > 24
        # Hidden and filtered entries still count, apart from repository and host bookkeeping.
        empty = all(entry.path in {".git", ".goodteam", ".DS_Store"} for entry in entries)
        overview = {"status": "observed", "empty": empty, "root_entries": names[:24], "truncated": partial}
        overview["summary"] = ("The local project directory is empty. There are no project files yet." if empty
                               else "The local project directory already contains entries.")
        if len(entries) <= 80 or any(entry.path == ".git" for entry in entries):
            overview["git_metadata_present"] = any(entry.path == ".git" for entry in entries)
        for candidate in ("readme.md", "readme.rst", "readme", "readme.txt"):
            if candidate in readmes:
                path = readmes[candidate]
                try:
                    content = repository.read_text(path, max_bytes=4096)
                except RepositoryAccessError:
                    overview["readme"] = {"path": path, "status": "unavailable"}
                else:
                    excerpt, _, clipped = redact_observation_text(content.text, limit=1000)
                    overview["readme"] = {"path": path, "excerpt": excerpt, "truncated": clipped or content.truncated}
                break
        repository.verify_root()
        return overview
