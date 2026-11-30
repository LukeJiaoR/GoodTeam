"""Project iterations must not reuse understanding of changed source files."""
import os

from goodteam_os.context import generate_context_entry, load_or_generate_context, read_context_entry
from goodteam_os.repository_context import collect_project_context


def test_context_cache_invalidates_changed_sources_and_regenerates_from_current_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    readme = root / "README.md"
    readme.write_text("# Project\n\n- Runtime: Python\n- Verify: pytest\n")
    config = tmp_path / "project.yaml"
    config.write_text(f"key: DEMO\nrepos:\n  root: {root}\n")

    first = load_or_generate_context(project_config=config, root=root, generate=True)
    assert first["generated"] and "Verify: pytest" in first["entry"]["understanding"]
    assert load_or_generate_context(project_config=config, root=root)["source"] == "l1_cache"
    assert any(packet["repo"] == "goodteam_context" for packet in collect_project_context(config))
    cache = root / ".goodteam" / "context"
    retained = {path.name: path.read_bytes() for path in cache.iterdir()}

    before = readme.stat()
    readme.write_text("# Project\n\n- Runtime: NodeJS\n- Verify: vitest\n")
    os.utime(readme, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert readme.stat().st_size == before.st_size  # Content, not mtime/size, is the freshness source.
    stale = load_or_generate_context(project_config=config, root=root)
    assert stale["needs_generation"] and stale["entry"] is None
    assert read_context_entry(root) is None
    current = collect_project_context(config)
    assert not any(packet["repo"] == "goodteam_context" for packet in current)
    assert "vitest" in "\n".join(packet["summary"] for packet in current)
    assert {path.name: path.read_bytes() for path in cache.iterdir()} == retained

    regenerated = load_or_generate_context(project_config=config, root=root, generate=True)
    assert regenerated["generated"] and "Verify: vitest" in regenerated["entry"]["understanding"]
    assert "Verify: pytest" not in regenerated["entry"]["understanding"]
    assert load_or_generate_context(project_config=config, root=root)["source"] == "l1_cache"


def test_source_manifest_round_trips_legacy_paths_and_rejects_incomplete_lists(tmp_path):
    files = [tmp_path / "one.md", tmp_path / """two's "draft": notes.md"""]
    for path in files:
        path.write_text(path.name)
    generate_context_entry(root=tmp_path, sources=[{"path": str(path)} for path in files])
    manifest = tmp_path / ".goodteam/context/sources.yaml"
    entry = read_context_entry(tmp_path)["sources"]
    assert [source["relative_path"] for source in entry["sources"]] == [p.name for p in files]

    index = manifest.with_name("index.md")
    original_index = index.read_bytes()
    index.write_text("an index from a different generation")
    assert read_context_entry(tmp_path) is None
    index.write_bytes(original_index)

    manifest.write_text(manifest.read_text().rsplit("\n- ", 1)[0] + "\n")
    assert read_context_entry(tmp_path) is None

    header = f"schema_version: {entry['schema_version']}\nunderstanding_sha256: {entry['understanding_sha256']}\nsources:\n"
    old_rows = [
        f"  - relative_path: {path.name!r}\n    snapshot_kind: file\n    sha256: {source['sha256']}\n"
        for path, source in zip(files, entry["sources"])
    ]
    manifest.write_text(header + "".join(old_rows))
    assert read_context_entry(tmp_path)["source"] == "l1_cache"
    manifest.write_text(header)
    files[0].write_text("changed after truncation")
    assert read_context_entry(tmp_path) is None
