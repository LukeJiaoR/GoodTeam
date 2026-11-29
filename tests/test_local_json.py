"""Contract tests for the file-only JSON helpers shared by Worker and Pi."""
import errno
import json
import os

import pytest

from goodteam_os import _local_json


def test_atomic_json_preserves_bytes_and_previous_record_on_failed_replace(tmp_path, monkeypatch):
    target = tmp_path / "retained" / "state.json"
    payload = {"value": "状态", "nested": [1, True]}
    _local_json.replace_json(target, payload, suffix=".tmp")
    before = target.read_bytes()
    assert before == json.dumps(payload, indent=2).encode("utf-8")
    assert _local_json.read_json_object(target) == payload

    def fail_replace(source, destination):
        assert os.path.basename(source).endswith(".tmp")
        assert destination == target
        raise OSError(errno.EIO, "failed replace")

    monkeypatch.setattr(_local_json.os, "replace", fail_replace)
    with pytest.raises(OSError, match="failed replace"):
        _local_json.replace_json(target, {"status": "completed"}, suffix=".tmp")
    assert target.read_bytes() == before
    assert list(target.parent.iterdir()) == [target]
