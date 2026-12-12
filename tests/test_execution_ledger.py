import pytest

from goodteam_os.execution.ledger import ExecutionLedger
from tests.review_workbench_helpers import seed_ledger


def test_execution_ledger_reads_archived_event_order_and_reports_malformed_records(tmp_path):
    execution_id, (_, _, events_path) = seed_ledger(tmp_path)
    ledger = ExecutionLedger(tmp_path)
    replay = ledger.replay(execution_id)
    assert replay["task"].issue_number == 216
    assert replay["run"].pr_number == 2160
    assert [event.payload["transition"] for event in replay["events"]] == [
        "pr_opened", "ci_observed", "review_recorded", "review_decision_recorded", "merge_completed",
    ]

    with events_path.open("a", encoding="utf-8") as events:
        events.write("not-json\n")
    with pytest.raises(ValueError, match=r"events\.jsonl: line 6:"):
        ledger.read_events(execution_id)
