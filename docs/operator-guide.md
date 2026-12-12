# GoodTeam Operator Guide

## Start a project

Run `goodteam restart` and open the Projects page. Import the local repository
and open Work. Project readiness records repository facts and preparation.
Configure the intended Worker and verify the Manager runtime in Team before
a real run.

```sh
goodteam restart
goodteam status
```

## Select and execute

Use **New task** to save a request or discuss the scope in the Task Assistant
conversation. Use **Manage tasks** to select a queued draft. Confirm the exact
draft to start the batch. Inspect Worker status in Work.

For work across several tasks, use the
[project continuation controls](project-continuation.md). Set the authorized
task inventory and iteration budget before confirming.

To hand an open GitHub Issue to the Manager of a registered project, use the
workspace that is serving that project. GoodTeam saves the source snapshot and
feeds it into the project conversation. Review the resulting work in Work.

```sh
goodteam task enqueue https://github.com/OWNER/REPO/issues/123 --workspace /path/to/workspace
```

An unconfirmed task saved with hosted Pi Web Search needs a new revision before
dispatch. In Work, choose **Remove retired Web Search**, review the updated
task, then confirm it. A continuation that captured the old task intent
also needs its scope confirmed again. Previously confirmed search-bound jobs keep their
original receipts and cannot be restarted. Inspect them through the existing
[batch recovery controls](project-batch-recovery.md).

## Verify and deliver

Inspect each original Worker report and the retained candidate.
Use [batch quality checks](project-batch-quality.md) for configured host
checks, independent review and bounded correction.
Use [batch recovery](project-batch-recovery.md) for a proven failed Worker.
An unknown process outcome needs reconciliation before the batch can release
that slot.

Use the repository’s authorized Git process to land the reviewed candidate.
Record delivery for that exact candidate in the batch. Follow the
[branch and worktree cleanup rules](development-branch-hygiene.md) after merge.

Use a disposable project and workspace for the
[local verification procedure](testing-strategy.md).

## Inspect historical execution evidence

Existing Issue execution records remain available as JSON by `execution_id`
and project root.

```sh
goodteam execution replay --project-root /path/to/project --execution-id EXECUTION_ID
goodteam execution review --project-root /path/to/project --execution-id EXECUTION_ID
```

The read API is `GET /api/executions/<id>` with `project_root`, optionally with
`/ledger` or `/review-workbench` appended to the path.
`GET /api/server-actions/audit?project=<key>` reads historical server-action records.
The standalone Dev Loop and old Execution write endpoints are retired. For a
current delivery, inspect the batch in Work by its `run_id` and use the existing
[batch quality and delivery controls](project-batch-quality.md).
