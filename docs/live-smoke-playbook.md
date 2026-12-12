# Live Smoke Playbook

Live smoke is the highest-confidence verification tier in GoodTeam.
It validates real system behavior in an isolated environment where possible,
not just unit or integration assumptions.

This guide defines when to use live smoke, how to run it safely, and how to
report evidence.

Related docs:

- [`testing-strategy.md`](testing-strategy.md) for Tier 4 definition.
- [`operator-guide.md`](operator-guide.md) for operator workflow.
- [`architecture.md`](architecture.md) for system boundaries.

## When To Use Live Smoke

Use live smoke when the change touches any of the following:

- Browser-visible behavior (dashboard, UI routing, rendering).
- Adapter behavior on the supported path, including GitHub Issue intake,
  native Manager or Worker runtimes and browser verification.
- Worker dispatch execution paths.
- Batch, delivery or continuation transitions that depend on runtime integration.
- Project root resolution or multi-project routing.

Do NOT use live smoke for:

- Pure documentation changes.
- Simple helpers or pure functions.
- Local formatting or lint fixes.

## Core Principle

```text
Never run mutating smoke commands against an active real project workspace.
```

Create a disposable target Git checkout and separate GoodTeam workspace,
project registry, operator state, and service port. Record the target's
starting commit. Import the disposable checkout and inspect project readiness
before confirming work. Worker preflight runs local availability and
configuration checks without a model request. A failure requires configuration
or retry. A warning requires acknowledgment before preparation can complete.

## Live Smoke Flow

```mermaid
flowchart TD
    Setup[Create isolated workspace]
    Start[Start GoodTeam runtime]
    Load[Load project config]
    Exercise[Exercise real path]
    Observe[Observe behavior]
    Capture[Capture evidence]
    Report[Report in PR]

    Setup --> Start
    Start --> Load
    Load --> Exercise
    Exercise --> Observe
    Observe --> Capture
    Capture --> Report
```

## Example: Dashboard Smoke

```text
Goal: verify Work shows the current task state and evidence.

Steps:
1. Start server in isolated workspace.
2. Open /projects/<KEY>/work.
3. Confirm the task state and next step are visible.
4. When a batch has run, confirm Work shows its evidence.
5. No console errors.
```

Evidence to capture:

- URL used
- project key
- visible task state
- evidence snapshot summary
- console logs (if any)

The browser fixture starts the normal GoodTeam server on an allocated loopback
port, imports a temporary Git checkout, and checks two task confirmations and
their isolated Worker results through review. With the frontend dependencies
installed, run it from `frontend/`.

```sh
npm run build
env -u GOODTEAM_DATABASE_URL -u GOODTEAM_TEST_DATABASE_URL -u GOODTEAM_DATABASE_SCHEMA \
  -u GOODTEAM_TASK_INPUT_STATE_DIR -u GOODTEAM_E2E_ROOT -u GOODTEAM_E2E_PORT \
  npm run test:e2e -- business-loop.spec.js
```

The browser fixture uses fake Workers. The [two-iteration checks](m0-product-acceptance.md#two-iteration-verification)
exercise verified landing, durable delivery receipts and the next Manager
choice with offline model fixtures.

## Example: API Smoke

```text
Goal: verify Work and its API show the same confirmed batch and evidence.

Steps:
1. Start GoodTeam in an isolated workspace and register its disposable project.
2. Queue a small task in Work and confirm that task revision.
3. Record the batch_run_id and query GET /api/state?project=<KEY>.
4. Query GET /api/projects/<KEY>/iteration-batches/<batch_run_id>.
5. Compare the saved batch state, Worker result and next step with Work.
```

Evidence:

- request/response logs
- state transition trace
- project key, batch run ID and relevant Worker job IDs

For compatibility checks, seed past execution evidence in the disposable
project and read `GET /api/executions/<id>/review-workbench?project_root=...`
and `GET /api/server-actions/audit?project=<KEY>`. The standalone Dev Loop and
Execution write endpoints return `404`. Use the project batches above to test
active delivery and the [local batch quality entry](project-batch-quality.md)
for configured checks or review.

## Example: Worker Dispatch Smoke

```text
Goal: verify worker executes bounded task correctly.

Steps:
1. Confirm a minimal task in Work with a scoped Worker and an explicit expected result.
2. Observe the Worker start and write its result in the isolated workspace.
3. Inspect the retained result and batch report for the original task and job IDs.
4. Verify the task enters review or reports the actual failure with its evidence.
```

Evidence:

- worker logs
- result artifact path
- provenance entry

## Failure Handling

If live smoke fails:

```mermaid
flowchart TD
    Failure[Smoke failure]
    CheckScope[Check scope correctness]
    CheckEnv[Check isolated env]
    CheckCode[Check code regression]
    Retry[Fix and retry]
    Escalate[Escalate or re-plan]

    Failure --> CheckScope
    CheckScope --> CheckEnv
    CheckEnv --> CheckCode
    CheckCode --> Retry
    Retry --> Escalate
```

Do not repeatedly retry without understanding failure class.

## Evidence Requirements

A valid live smoke report should include:

- What was tested (explicit scope).
- How isolation was ensured.
- What was observed (not just "passed").
- Any logs or screenshots.
- Whether behavior matches expected contract.

## Anti-Patterns

Avoid:

- Running smoke directly on production-like or shared workspace.
- Treating unit test success as substitute for live smoke.
- Running smoke without capturing reproducible evidence.
- Mixing multiple unrelated checks in one smoke run.
- Reporting only "no errors" without context.

## Operator Responsibility

Live smoke is not fully automated trust. It is a verification tool for the
operator.

Even when smoke passes, the operator must still:

- confirm correct project context,
- confirm correct branch/run,
- confirm expected behavior matches spec,
- ensure no hidden side effects.

## Summary

Live smoke exists to catch the failures that unit tests and CI cannot see:

- routing issues,
- UI/state mismatches,
- adapter inconsistencies,
- runtime integration bugs.

It should be used sparingly, deliberately, and always with clear evidence.
