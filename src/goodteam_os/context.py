"""[INPUT]: 已选仓库来源及项目理解缓存。
[OUTPUT]: 仅在理解摘要和来源记录完整且仍匹配时复用项目上下文。
[POS]: 供项目理解生成、估算与 Manager 后续迭代读取。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

import yaml

from goodteam_os.repository_context import (
    collect_project_context, render_shallow_directory_tree, summarize_context_file, visible_context_name,
)


CONTEXT_DIR_NAME = ".goodteam/context"
UNDERSTANDING_FILE = "understanding.md"
INDEX_FILE = "index.md"
SOURCES_FILE = "sources.yaml"
SOURCES_SCHEMA = "project_context_sources.v2"

_SKELETON_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx"}
_JS_SIGNATURE = re.compile(
    r"^\s*(?:(?:export\s+)?(?:async\s+)?function\s+[A-Za-z_$][\w$]*\s*\([^)]*\)"
    r"|export\s+(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)"
)


def read_context_entry(root: Path) -> dict[str, object] | None:
    context_dir = root / CONTEXT_DIR_NAME
    understanding = _read_text_if_present(context_dir / UNDERSTANDING_FILE)
    if not understanding.strip():
        return None
    index = _read_text_if_present(context_dir / INDEX_FILE)
    manifest = _read_source_manifest(context_dir / SOURCES_FILE)
    sources = manifest.get("sources")
    legacy = "source_count" not in manifest and "index_sha256" not in manifest
    if legacy and sources == "" and index == _deterministic_index([]):
        sources = manifest["sources"] = []  # The original writer emitted a bare sources: for an empty list.
    if (manifest.get("schema_version") != SOURCES_SCHEMA
            or manifest.get("understanding_sha256") != _digest(understanding)
            or not isinstance(sources, list)
            or not _sources_current(sources, root)):
        return None
    if legacy:
        # The old index has one bullet per source. Either a topic or a path
        # can contain a newline, so count markers in its original rendering.
        if not index.startswith("# Context Index\n") or index.count("\n- ") != _deterministic_index(sources).count("\n- "):
            return None
    elif manifest.get("source_count") != str(len(sources)) or manifest.get("index_sha256") != _digest(index):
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
    return "\n".join(lines)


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
    files = []
    for parent, directories, names in os.walk(root):
        directories[:] = [name for name in directories if visible_context_name(name)]
        for name in names:
            path = Path(parent) / name
            if visible_context_name(name) and path.suffix in _SKELETON_SUFFIXES and path.is_file():
                files.append(path)
    return sorted(files, key=lambda path: str(path.relative_to(root)).lower())


def _render_directory_tree(root: Path) -> str:
    return render_shallow_directory_tree(root) or f"{root.name}/"


def _file_signatures(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix != ".py":
            return [match.group().strip() for line in text.splitlines() if (match := _JS_SIGNATURE.match(line))]
        tree = ast.parse(text)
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
    return _cap(summarize_context_file(content).strip())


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
    root = root.resolve()
    if path.is_relative_to(root):
        record["relative_path"] = str(path.relative_to(root))
    record["snapshot_kind"] = ("file" if path.is_file() else "directory_tree"
                               if source.get("purpose") == "Shallow project directory overview" else "code_skeleton")
    captured = source.get("source_sha256")
    if (record["snapshot_kind"] in {"directory_tree", "code_skeleton"} and isinstance(source.get("summary"), str)
            and source.get("purpose") in {"Shallow project directory overview", "Code skeleton", "Project context directory"}):
        captured = _digest(source["summary"])
    record["sha256"] = captured or _source_digest(record, root)
    return record
