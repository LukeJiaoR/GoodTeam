"""[INPUT]: 已选仓库来源及项目理解缓存。
[OUTPUT]: 仅在理解摘要和来源记录完整且仍匹配时复用项目上下文。
[POS]: 供项目理解生成、估算与 Manager 后续迭代读取。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from __future__ import annotations

import ast
import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

import yaml


CONTEXT_DIR_NAME = ".goodteam/context"
UNDERSTANDING_FILE = "understanding.md"
INDEX_FILE = "index.md"
SOURCES_FILE = "sources.yaml"
SOURCES_SCHEMA = "project_context_sources.v2"

_IGNORED_DIRS = {".git", ".goodteam", ".venv", "__pycache__", "node_modules", "dist", "build", ".next"}
_TEXT_SUFFIXES = {".js", ".jsx", ".ts", ".tsx"}


def read_context_entry(root: Path) -> dict[str, object] | None:
    context_dir = root / CONTEXT_DIR_NAME
    understanding = _read_text_if_present(context_dir / UNDERSTANDING_FILE)
    if not understanding.strip():
        return None
    index = _read_text_if_present(context_dir / INDEX_FILE)
    manifest = _read_source_manifest(context_dir / SOURCES_FILE)
    sources = manifest.get("sources")
    if (manifest.get("schema_version") != SOURCES_SCHEMA
            or manifest.get("understanding_sha256") != _digest(understanding)
            or ("index_sha256" in manifest and manifest["index_sha256"] != _digest(index))
            or not isinstance(sources, list)
            or ("source_count" in manifest and manifest["source_count"] != str(len(sources)))
            or not _sources_current(sources, root)):
        return None
    return {
        "understanding": understanding,
        "index": index,
        "sources": manifest,
        "source": "l1_cache",
    }


def estimate_context_tokens(sources: list[dict]) -> dict[str, int]:
    total = 0
    for source in sources:
        content = source.get("content")
        if isinstance(content, str):
            total += len(content.encode("utf-8"))
            continue
        path_value = source.get("path")
        if path_value:
            try:
                path = Path(str(path_value))
                if path.is_file():
                    total += path.stat().st_size
                    continue
            except OSError:
                pass
        summary = source.get("summary")
        if isinstance(summary, str):
            total += len(summary.encode("utf-8"))
    return {"bytes": total, "est_tokens": total // 4, "source_count": len(sources)}


def build_code_skeleton(root: Path, *, max_files: int = 400, max_bytes: int = 1_000_000) -> str:
    root = root.resolve()
    lines = ["# Directory Tree", _render_directory_tree(root), "", "# File Inventory"]
    scanned = 0
    consumed = 0
    for path in _iter_skeleton_files(root):
        if scanned >= max_files or consumed >= max_bytes:
            lines.append("- ...")
            break
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if consumed + size > max_bytes:
            break
        signatures = _file_signatures(path)
        if not signatures:
            continue
        scanned += 1
        consumed += size
        relative = path.relative_to(root)
        lines.append(f"- {relative}")
        lines.extend(f"  - {signature}" for signature in signatures)
    return "\n".join(line for line in lines if line is not None)


def generate_context_entry(
    *,
    sources: list[dict],
    root: Path,
    generator: Callable[[str], str] | None = None,
) -> dict[str, str]:
    context_dir = root / CONTEXT_DIR_NAME
    context_dir.mkdir(parents=True, exist_ok=True)
    source_records = [_source_record(source, root=root) for source in sources]
    understanding = _deterministic_understanding(sources)
    if generator is not None:
        understanding = generator(understanding)
    index = _deterministic_index(sources)
    source_record = {
        "schema_version": SOURCES_SCHEMA,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "understanding_sha256": _digest(understanding),
        "index_sha256": _digest(index),
        "source_count": str(len(source_records)),
        "sources": source_records,
    }
    if not _sources_current(source_records, root):
        raise ValueError("Project context sources changed during generation; regenerate from current sources.")

    understanding_path = context_dir / UNDERSTANDING_FILE
    index_path = context_dir / INDEX_FILE
    understanding_path.write_text(understanding, encoding="utf-8")
    index_path.write_text(index, encoding="utf-8")
    (context_dir / SOURCES_FILE).write_text(
        yaml.safe_dump(source_record, sort_keys=False, allow_unicode=True), encoding="utf-8",
    )
    return {
        "understanding_path": str(understanding_path),
        "index_path": str(index_path),
        "source": "generated",
    }


def load_or_generate_context(
    *,
    project_config: Path | None,
    root: Path,
    generate: bool = False,
    generator: Callable[[str], str] | None = None,
) -> dict[str, object]:
    entry = read_context_entry(root)
    if entry is not None:
        return {"entry": entry, "estimate": None, "generated": False, "source": "l1_cache"}

    from goodteam_os.repository_context import collect_project_context

    sources = collect_project_context(project_config)
    if not sources:
        sources = [
            {
                "repo": "root",
                "path": str(root),
                "purpose": "Code skeleton",
                "summary": build_code_skeleton(root),
            }
        ]
    estimate = estimate_context_tokens(sources)
    if not generate:
        return {"entry": None, "estimate": estimate, "generated": False, "needs_generation": True}
    generate_context_entry(sources=sources, root=root, generator=generator)
    return {"entry": read_context_entry(root), "estimate": estimate, "generated": True}


def _read_text_if_present(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _read_source_manifest(path: Path) -> dict:
    text = _read_text_if_present(path)
    try:
        # The original v2 writer indented its list and wrote Python repr for
        # quoted values. Bare legacy strings can contain YAML indicators.
        header, legacy, entries = text.partition("\nsources:\n  - ")
        if legacy:
            return {**_legacy_manifest_fields(header), "sources": [
                _legacy_manifest_fields(row) for row in entries.split("\n  - ")
            ]}
        # The v2 API treats every scalar, including timestamps, as text.
        record = yaml.load(text, Loader=yaml.BaseLoader)
    except (ValueError, SyntaxError, yaml.YAMLError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _legacy_manifest_fields(block: str) -> dict[str, str]:
    fields = {}
    for line in block.splitlines():
        key, value = line.strip().split(": ", 1)
        if value[:1] in {"'", '"'} and value.endswith(value[0]):
            value = ast.literal_eval(value)
        if key in fields or not isinstance(value, str):
            raise ValueError("Invalid legacy context field")
        fields[key] = value
    return fields


def _iter_skeleton_files(root: Path):
    for path in sorted(root.rglob("*"), key=lambda item: str(item.relative_to(root)).lower()):
        if any(part in _IGNORED_DIRS or part.startswith(".") for part in path.relative_to(root).parts):
            continue
        if path.is_file() and (path.suffix == ".py" or path.suffix in _TEXT_SUFFIXES):
            yield path


def _render_directory_tree(root: Path) -> str:
    try:
        from goodteam_os.repository_context import render_shallow_directory_tree

        tree = render_shallow_directory_tree(root)
        if tree:
            return tree
    except Exception:
        pass
    lines = [f"{root.name}/"]
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return "\n".join(lines)
    for child in children:
        if child.name in _IGNORED_DIRS or child.name.startswith("."):
            continue
        lines.append(f"- {child.name}{'/' if child.is_dir() else ''}")
    return "\n".join(lines)


def _file_signatures(path: Path) -> list[str]:
    if path.suffix == ".py":
        return _python_signatures(path)
    if path.suffix in _TEXT_SUFFIXES:
        return _js_ts_signatures(path)
    return []


def _python_signatures(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return []
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = [ast.unparse(base) for base in node.bases]
            suffix = f"({', '.join(bases)})" if bases else ""
            lines.append(f"class {node.name}{suffix}:")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            lines.append(f"{prefix} {node.name}({_format_arguments(node.args)}):")
    return lines


def _format_arguments(args: ast.arguments) -> str:
    parts = [arg.arg for arg in args.posonlyargs + args.args]
    if args.vararg is not None:
        parts.append(f"*{args.vararg.arg}")
    parts.extend(arg.arg for arg in args.kwonlyargs)
    if args.kwarg is not None:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


def _js_ts_signatures(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    signatures: list[str] = []
    patterns = [
        re.compile(r"^\s*export\s+(?:async\s+)?function\s+[A-Za-z_$][\w$]*\s*\([^)]*\)"),
        re.compile(r"^\s*export\s+(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*=\s*(?:async\s*)?\([^)]*\)\s*=>"),
        re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+[A-Za-z_$][\w$]*\s*\([^)]*\)"),
    ]
    for line in lines:
        for pattern in patterns:
            match = pattern.match(line)
            if match:
                signatures.append(match.group(0).strip())
                break
    return signatures


def _deterministic_understanding(sources: list[dict]) -> str:
    sections = ["# GoodTeam Project Understanding", ""]
    for index, source in enumerate(sources, start=1):
        purpose = str(source.get("purpose") or source.get("topic") or "Context source")
        location = str(source.get("path") or source.get("url") or "")
        summary = _source_summary(source)
        sections.extend([f"## {index}. {purpose}", "", f"- Source: {location or 'inline'}", f"- Summary: {summary}", ""])
    return "\n".join(sections).strip() + "\n"


def _deterministic_index(sources: list[dict]) -> str:
    lines = ["# Context Index", ""]
    for source in sources:
        topic = str(source.get("topic") or source.get("purpose") or "Context source")
        location = str(source.get("path") or source.get("url") or "inline")
        lines.append(f"- {topic}: {location}")
    return "\n".join(lines).strip() + "\n"


def _source_summary(source: dict) -> str:
    summary = source.get("summary")
    if isinstance(summary, str) and summary.strip():
        return _cap(summary.strip())
    content = source.get("content")
    if isinstance(content, str) and content.strip():
        return _summarize_text(content)
    path_value = source.get("path")
    if path_value:
        try:
            path = Path(str(path_value))
            if path.is_file():
                return _summarize_text(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            pass
    return "No readable summary available."


def _summarize_text(content: str) -> str:
    try:
        from goodteam_os.repository_context import summarize_context_file

        return _cap(summarize_context_file(content).strip())
    except Exception:
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        return _cap(" ".join(lines[:6]))


def _cap(value: str, limit: int = 1200) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _source_digest(source: dict, root: Path) -> str:
    kind = source.get("snapshot_kind")
    if kind == "captured":
        # URL/inline content is a captured snapshot. Reads never fetch a URL.
        return str(source.get("sha256", ""))
    path = root / source["relative_path"] if "relative_path" in source else Path(source["path"])
    if kind == "file" and path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    if path.is_dir():
        if kind == "directory_tree":
            return _digest(_render_directory_tree(path))
        if kind == "code_skeleton":
            return _digest(build_code_skeleton(path))
    raise ValueError("Project context source is unavailable.")


def _sources_current(sources: list[dict], root: Path) -> bool:
    try:
        return all(isinstance(source, dict) and all(isinstance(value, str) for value in source.values())
                   and re.fullmatch(r"[a-f0-9]{64}", source.get("sha256", ""))
                   and _source_digest(source, root) == source["sha256"] for source in sources)
    except (OSError, ValueError, KeyError):
        return False


def _source_record(source: dict, *, root: Path) -> dict[str, str]:
    record = {key: str(source[key]) for key in ("repo", "path", "url", "purpose", "topic", "kind", "value")
              if key in source and source[key] != ""}
    if not record.get("path"):
        return {**record, "snapshot_kind": "captured",
                "sha256": _digest(str(source.get("content") or source.get("summary") or ""))}
    path = Path(record["path"]).resolve()
    record["path"] = str(path)
    if path.is_relative_to(root.resolve()):
        record["relative_path"] = str(path.relative_to(root.resolve()))
    record["snapshot_kind"] = ("file" if path.is_file() else "directory_tree"
                               if source.get("purpose") == "Shallow project directory overview" else "code_skeleton")
    record["sha256"] = _source_digest(record, root)
    return record
