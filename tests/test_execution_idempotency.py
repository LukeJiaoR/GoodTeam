from goodteam_os.execution.idempotency import execution_id_from_task, task_id_from_github_issue


def test_archived_issue_snapshot_keeps_the_original_task_and_execution_identity():
    task_id = task_id_from_github_issue(" lukejiaor/goodteam ", 220)
    assert task_id == "task_6cbcd80b063928a8d91d676a9cb2b95e"
    assert execution_id_from_task(task_id) == "exec_d72afff76d2f4d481f00f65f9018fdce"
