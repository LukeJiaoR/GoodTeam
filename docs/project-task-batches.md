# Running a project task batch

Manager compares existing project cards and proposes an iteration. Review the
recommendation in Work and choose **Run selected tasks now (uses model)** to
queue and confirm the displayed tasks in one action. Choose **Add selected
tasks to existing queue** to prepare or start the work later. Confirmation
authorizes the configured Workers for those exact task revisions.

The Task Assistant uses the existing `dispatch_tracks` pool, with at most ten
simultaneous Workers and queued overflow. Tasks can share a Worker role; each
task has its own track and Worker job identity. Concurrent writers need
explicit disjoint `write_domains`. Writing tasks run in a retained Git copy;
captured changes are checked against the approved paths before fan-in. Manager
can choose a read-only assignment for investigation or planning. When there is
no Git commit yet, a batch of read-only tasks without project setup can use an
isolated directory snapshot with the same task and Worker identities. The
original directory is unchanged. These reports are review evidence and have no
Git delivery candidate. Batch admission checks task claims, write-domain
conflicts and Goal authority.

The existing queue saves confirmation and runtime inputs before execution.
The original project cards receive the batch/dispatch/job IDs. Retrying the
same queued revisions reads the existing dispatch request and result receipts;
it never creates a new execution identity. Interrupted Workers remain blocked
until their original outcome can be reconciled. Retained output is preserved.

Successful tasks move to **review**. Failed or unverifiable tasks move to
**blocked**. A partial failure or file collision blocks batch integration;
successful sibling outputs remain inspectable. The source checkout is never
the Worker cwd or integration target. The candidate path and commit in the
batch result identify the retained fan-in for independent review and explicit
delivery confirmation. Worker success alone never marks project work done.

Delivery revalidates every retained Worker result, reusing the opened workspace
for results from the same dispatch. After an authorized retry, preserved Worker
results are checked against their original dispatch rather than the retry's
workspace. Quality views bind the displayed candidate and validation receipts
to the same read; delivery independently checks the exact landed Git revision
and the configured review policy.

On the project Task Assistant actions endpoint, `start_iteration_choice` takes
the displayed `expected_choice_event_id` and `confirmed: true`. Repeating the
same confirmation uses the original batch after the backlog advances.
`start_queued_task_batch` takes `proposal_ids`, an `expected_revisions`
object mapping each proposal ID to its revision, and `confirmed: true`. HTTP
execution runs in the background. Authorized project continuation calls the
same `run_queued_iteration_batch` service in the background so Stop stays responsive. The session's batch
metadata is a confirmation/result projection; the existing task ledger and
dispatch receipts remain authoritative for work and execution respectively.

Protected Skill execution keeps its existing protocol: a project batch refuses
it when ordinary per-task Git isolation cannot be established. GitHub automatic
CI remains paused.

The Work page reads execution state from confirmed task batches and their
Worker receipts. Selecting a queued task prepares the exact revision for
confirmation. A chat draft uses the same batch admission on confirmation.

## Local verification

`tests/test_project_iteration_execution.py` runs eleven credential-free CLI
subprocess fixtures through Manager choice, the queue, the real dispatch pool,
isolated Git copies, fan-in, original-card settlement and idempotent replay.
It observes ten concurrent processes, the queued eleventh, and separate task
results for the same role. A representative scope-violation check proves an
out-of-scope captured change cannot become a successful candidate. These
fixtures verify orchestration, not the quality of a paid model's coding work.


## Ordinary Codex Worker permissions

Team can set a project default for ordinary Codex Workers and configure each
Role to inherit it, override individual fields, or let the Manager choose
within the Role's configured limits. Without explicit configuration, new and
historical tasks retain their existing launch policy. The supported choices
are read-only with `never` approval, or workspace-write with `never` or
native Auto-review. Auto-review requires a compatible Codex executable and an
explicit setting changed from local Team settings. Codex may approve an individual action beyond its
default sandbox in that mode. GoodTeam still runs the Worker in the task's
isolated Git checkout and checks the candidate's delivery scope.

An empty declared write scope means the task may supply evidence without
delivering any source changes. Keep transient QA screenshots and reports
under an existing ignored output directory, such as StockFlow's
`test-results/`, and refer to it relative to the retained job checkout in the
Worker report. Files tracked by Git remain part of candidate verification.
A task with declared source write paths requires workspace-write.

Task confirmation saves the requested settings, resolved values and their
sources. Recovery reuses that confirmation. A continuation that was approved
with these settings requires a new confirmation if the Team permission policy
changes. Existing protected review, explicit read-only task contracts and
foreground Manager permissions retain their original paths. A stricter host
sandbox still applies. Other Worker adapters use their existing settings.

Work shows the saved permissions, the launch modes and any settings or
reviewer decisions observed in the Codex session. Native observations can be
absent when the executable cannot start or does not emit those records.

The [StockFlow QA run](verification/qa-codex-auto-review-20261202.md) records a
real task selection, the native approval decisions and the Worker's screenshots.

## Controller restarts during ordinary Codex execution

For ordinary Codex-only batches started in the POSIX Web service, the confirmed
batch owns a separate process. This covers initial batches without custom
Workspace preparation or a protected candidate source. The original Worker can return through the
same dispatch and report after a controller restart. Work continues to expose
the original Worker and forwards Stop to the process that owns its live
invocation. Pending tasks still pass the original authority and capacity
checks before launch. A retained invocation with unresolved terminal evidence
continues to require reconciliation. Results enter review for separate
acceptance.
The POSIX Web process may exit while its confirmed batch is working. Use the
original Worker Stop to stop its job. A host restart or system service manager
that terminates the entire process group can still interrupt the batch.
