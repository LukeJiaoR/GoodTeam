"""Exact diff classification uses existing focused targets and handles removed tests."""

import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def classifier():
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "_goodteam_lean_ci_classifier", root / "scripts" / "ci" / "classify_changes.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_changed_feature_targets_still_exist_after_pruning(classifier):
    root = Path(__file__).resolve().parents[1]
    plan = classifier.classify_changes((
        classifier.Change("M", ("src/goodteam_os/project_iteration.py",)),
        classifier.Change("M", ("frontend/src/features/runs/WorkPage.jsx",)),
    ))
    assert "tests/test_project_iteration.py" in plan.backend_test_targets
    assert "tests/test_web_cors.py" in plan.backend_test_targets
    assert all((root / name).is_file() for name in plan.backend_test_targets)


def test_removed_paths_do_not_enter_the_focused_test_command(classifier):
    changes = classifier.parse_name_status(
        b"D\0tests/test_debate.py\0"
        b"R100\0tests/test_graph.py\0tests/test_tasks.py\0"
    )
    plan = classifier.classify_changes(changes)

    assert plan.backend == "full"
    assert plan.backend_test_targets == ("tests/test_tasks.py",)
