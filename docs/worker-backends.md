# Worker Backends Reference

GoodTeam dispatches bounded work to worker backends. A backend may be a real
agent CLI, a deterministic fake worker, a human placeholder, or a no-op path.
The original task cards and confirmed batch own execution and delivery state.
Workers produce artifacts and evidence for that batch.

For project-level backend configuration, read
[`config-reference.md`](config-reference.md).

## Backend Lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor Operator as Human operator
    participant GT as GoodTeam
    participant Store as Job store
    participant Backend as Worker backend
    participant Target as Target repo
    participant Evidence as Artifacts/provenance

    Operator->>GT: Confirm scoped task revision
    GT->>Store: Create queued job
    GT->>Backend: Send role, task, constraints, context
    Backend->>Store: Mark running and heartbeat
    Backend->>Target: Read or write scoped files
    Backend->>Evidence: Write result, logs, handles
    Backend->>Store: Mark completed or failed
    GT-->>Operator: Surface result and next gate evidence
```

## Backend Modes

| Mode | Use for | Notes |
| --- | --- | --- |
| `fake` | First-run demos, deterministic smoke, credential-free local tests. | Good default for onboarding and docs examples. |
| `anthropic` | Claude CLI-backed agent work. | Requires local CLI and credential readiness. |
| `codex` | Codex CLI-backed agent work. | Requires local CLI and credential readiness. |
| `codebuddy` | CodeBuddy Code tasks through the isolated project batch. | Uses the local CLI and its saved sign-in. |
| `pi` | Pi RPC persistent-session agent work. | Optional; supports resume, steering, follow-up, abort, and incremental event replay. |
| `human` | Human-performed or externally coordinated work. | Useful when GoodTeam should track the slot but not run an agent. |
| `noop` | Disabled or intentionally inert work. | Should not be mistaken for completed implementation. |

The committed `projects/example.yaml` uses `fake` by default so a new user can
reach an approval gate without model credentials.

## Dispatch Packet Concept

A useful dispatch packet contains:

```mermaid
flowchart TD
    Dispatch[Dispatch packet]
    Dispatch --> Role[Role]
    Dispatch --> Task[Task]
    Dispatch --> Constraints[Constraints and non-goals]
    Dispatch --> Context[Project/run context]
    Dispatch --> Scope[Files or surfaces in scope]
    Dispatch --> Verification[Expected verification]
    Dispatch --> Output[Expected result artifact]
```

Operator rule: if the task cannot be stated as a bounded packet, do not dispatch
it yet. Re-plan or split it.

## Configure roles in Team

The Team page lists roles by responsibility.

| Responsibility | Roles |
| --- | --- |
| Requirements & planning | Research, Product / Requirement, Architect, Review, Planner |
| Design & implementation | UI, Implementation, Frontend, Backend |
| Quality & delivery | QA, Code review, Release |
| Learning & knowledge | Retro / Memory |

The Task Assistant has its own configuration above these groups. Grouping is a
presentation aid; it does not change role identities or dispatch boundaries.
Additional server-defined roles appear under Other responsibilities.

Use a role's **Configure** button to set its agent, model, and reasoning depth.
**Configure group** and **Bulk configure** apply the same settings to selected
enabled roles. Open the role's status to manage its methods or enablement.
Saving applies a shared configuration to the role's Workers and sets up one
Worker if the role is empty. The Team decision preserves names, individual
instructions, paused states, and explicit runtime links.

Open **Worker management** to create, edit, pause, or activate individual Workers.
New Workers use the project's default agent explicitly. Leave the model empty to
use the selected agent's default. Use **Enter model ID** when model discovery is
unavailable. The Task Assistant's **Save and check connection** action checks its
model connection.

The default backend is `codex`, and new Codex configurations preselect
`gpt-5.6-sol`. The default `balanced` model profile and the Codex adapter fallback
also use `gpt-5.6-sol`; `GOODTEAM_CODEX_MODEL` can still override the adapter
fallback. Explicitly selected project backends, other named profiles, and saved
Worker configurations retain their settings. When a group's Workers share one
configuration, the dialog prefills that existing configuration.

## Role Backend Selection

Project config has a global default and optional per-role overrides:

```yaml
worker_backend:
  mode: fake
workers:
  ui: fake
  implementation: codex
  qa: fake
```

Anything omitted under `workers` falls back to `worker_backend.mode`.

Use per-role overrides when different roles need different cost, capability, or
risk profiles. For example, implementation may use a coding backend while QA uses
a cheaper or deterministic backend for a narrow check.

## Readiness Checks

Before running real backends, use doctor-style readiness checks.

A backend is not ready if:

- the CLI is not on `PATH`,
- credentials are missing,
- a stale environment variable shadows the intended auth file,
- the selected model profile does not match the backend,
- the target repo path is wrong or unavailable.

```mermaid
flowchart TD
    Config[Project config]
    Doctor[Doctor/readiness]
    CLI[CLI present]
    Auth[Credentials ready]
    Path[Repo path valid]
    Ready[Backend ready]
    Blocked[Fix before dispatch]

    Config --> Doctor
    Doctor --> CLI
    Doctor --> Auth
    Doctor --> Path
    CLI --> Ready
    Auth --> Ready
    Path --> Ready
    CLI --> Blocked
    Auth --> Blocked
    Path --> Blocked
```

Do not discover auth failures by dispatching expensive or mutating work. Preflight
first.

## CodeBuddy Code

Run `codebuddy` to sign in as the OS user that runs GoodTeam. The Worker
invokes the local CLI directly. CodeBuddy stores and refreshes its sign-in.
For explicit service credentials, set `CODEBUDDY_API_KEY` or
`CODEBUDDY_AUTH_TOKEN`. The service finds `codebuddy` on its PATH or uses
`GOODTEAM_CODEBUDDY_PATH` when the binary is outside its PATH. Keep the CLI's
runtime on the service PATH. `goodteam-os doctor` checks CLI availability.
The CLI validates the saved sign-in when a task runs. See Tencent's
[headless mode](https://www.codebuddy.cn/docs/cli/headless) and
[authentication options](https://www.codebuddy.cn/docs/cli/iam).

In **Team**, configure a role and select `codebuddy` as its Agent.
Leave the model empty for the CLI default or enter a CodeBuddy model ID.
Confirm queued tasks as usual. The adapter gives CodeBuddy file tools in
the isolated workspace. Read-only tasks receive Read, Glob and Grep.
Writable tasks also receive Edit and Write. On macOS, both can run local shell
commands and checks through `goodteam_terminal`. The sandbox gives each command
temporary scratch space and limits file writes to a writable task's own
workspace. Network operations and writes to Git metadata are unavailable in
this tool. Batch fan-in checks changed paths before review.
Projects carrying `.codebuddy/models.json` need a separate source
configuration for this backend because the CLI loads that file as a model
endpoint override.

GoodTeam reads the CLI's final JSON record and saves the answer as the Worker
result. A JSON execution error blocks the task even when the CLI exits with
code zero. A successful task enters review with its attributed changes.

## Pi Persistent Sessions

Pi is the first backend that does not use the one-shot `CLI_BACKENDS` execution
loop. `pi` is the canonical adapter and `pi-rpc` is an accepted compatibility
alias. Install the optional CLI yourself; GoodTeam never installs it:

```bash
npm install -g @earendil-works/pi-coding-agent
```

Configure Pi through local environment settings. Empty provider and thinking
values use Pi defaults; an empty or `auto` model does not force a model:

```bash
export GOODTEAM_PI_PATH=pi
export GOODTEAM_PI_PROVIDER=anthropic
export GOODTEAM_PI_MODEL=auto
export GOODTEAM_PI_THINKING_LEVEL=medium
export GOODTEAM_PI_SESSION_DIR=/absolute/customer-owned/path/pi-sessions
```

Select and verify it like other workers:

```yaml
worker_backend:
  mode: pi
workers:
  implementation: pi
```

```bash
goodteam-os doctor --project-config projects/DEMO.local.yaml
goodteam-os serve --workspace /tmp/goodteam-demo-run
```

Open the project's Work page and queue a scoped task through the Manager.

The runtime boundary is:

```mermaid
flowchart TD
    Job[GoodTeam task/job]
    Policy[GoodTeam runtime policy + worktree]
    Pi[Pi RPC session]
    Tools[Pi tools/model execution]
    Evidence[GoodTeam result/evidence/session metadata]
    Job --> Policy --> Pi --> Tools --> Evidence
```

Each job stores `pi_session.json`, `pi_protocol.jsonl`, `pi_events.jsonl`, and
`pi_entries.jsonl` beside the normal `result.md`, `stdout.txt`, `stderr.txt`, and
`status.json`. Session files live under `GOODTEAM_PI_SESSION_DIR`, or by default
under `<project-root>/.goodteam/pi/sessions/`. All of these remain local. GoodTeam
does not publish or upload Pi sessions, transcripts, diffs, or build logs.

New jobs use `session_policy=new`. Infrastructure recovery of the same job reuses
its recorded session without sending the initial prompt twice. A later attempt
may resume only when its caller explicitly supplies a trusted `worker_session_ref`;
GoodTeam validates the project and execution lineage and rejects arbitrary paths.
After a service restart the runtime starts a new `pi --mode rpc` process and uses
Pi's `switch_session` command; PID is never treated as persistent identity.

Control an explicitly bound active job from another shell:

```bash
goodteam-os worker-session status --project-root /path/to/project --job-id job-...
goodteam-os worker-session steer --project-root /path/to/project --job-id job-... --message "Focus on the failing test"
goodteam-os worker-session follow-up --project-root /path/to/project --job-id job-... --message "Also summarize risks"
goodteam-os worker-session abort --project-root /path/to/project --job-id job-... --reason "Operator stopped the run"
```

Pi itself does not provide a filesystem, process, or network permission boundary.
GoodTeam therefore continues to choose the runtime cwd, enforce its existing
worktree/sandbox policy, record claimed paths, and bind job and session evidence
to the confirmed batch.

GoodTeam-hosted Pi Web Search is retired. For an unconfirmed queue item carrying
an old search allowance, choose **Remove retired Web Search** in Work and
confirm the new task revision. A retained job with the old search allowance is
blocked from start or resume. Its original receipts remain available for
[batch recovery](project-batch-recovery.md).

## Result Semantics

A worker result should be treated as evidence, not as approval.

GoodTeam captures the confirmed task's scope and runtime for each job. The
Manager can consider later messages and completed Worker evidence when deciding
what to verify or propose next. Existing jobs keep their materialized input.
See [project task batches](project-task-batches.md) for input binding and
[continuation](project-continuation.md) for follow-up decisions.

Result files can answer:

- what the worker attempted,
- what files or surfaces it touched,
- what commands it ran,
- what failed,
- what it recommends next.

They do not answer:

- whether the work is safe to merge,
- whether the evidence is sufficient,
- whether the product intent was correct.

Those are human gate decisions.

## Failure Handling

```mermaid
flowchart TD
    Failure[Worker failed]
    Classify[Classify failure]
    Auth[Auth/CLI readiness]
    Infra[Infra/flaky]
    Spec[Ambiguous or wrong spec]
    Code[Implementation bug]
    Retry[Retry with bounded fix]
    Escalate[Escalate to operator]
    Replan[Re-plan task]

    Failure --> Classify
    Classify --> Auth
    Classify --> Infra
    Classify --> Spec
    Classify --> Code
    Auth --> Escalate
    Infra --> Retry
    Spec --> Replan
    Code --> Retry
```

Do not repeatedly retry the same job without changing the cause. A repeated
failure should produce better evidence, not just more logs.

For an ordinary CLI job with an explicit invocation budget, start the isolated
service with `GOODTEAM_WORKER_MAX_ATTEMPTS=1`. The cap is captured in each new
CLI job and cannot increase when the service restarts; the current environment
can further reduce it. Valid values are 1–3; invalid values fail before dispatch.
This caps automatic CLI invocations per job, not provider requests or manual
retries/new jobs. Session backends and native admitted protocols retain their
own limits. Do not use this setting as a monetary or provider-request cap.

For longer approved work, the local service can set
`GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS` to an integer from 1 to 3600 seconds.
The default remains 1800 seconds. Each new ordinary CLI job captures this
per-attempt deadline in `cli_timeout_seconds`; later environment changes cannot
extend that job or its retries. Jobs created before this setting retain the
1800-second default. Invalid configuration fails before creating a job.
The runtime status records the actual `timeout_seconds`. This setting does not
change protected task/Skill/native correction budgets, session backends,
invocation counts, approval or Stop controls. Configure it locally before a
new authorized attempt; never rewrite a timed-out job as completed.

A host CLI timeout stops for human attention without an automatic retry,
regardless of auth/network text in partial logs. This requires both the host's
deadline summary and no process exit code. A normal nonzero CLI exit reporting a
provider or tool timeout remains eligible for bounded transient retries.

Each finished ordinary CLI attempt retains its result, stdout, stderr and status
under a unique job-local `attempt-*` directory before another retry begins. The
retained status includes its attempt count, failure class when failed, and the
decision to retry, escalate, hand off, or finish successfully. Top-level and
`invocation_evidence` output paths, including transcript aliases of copied files,
refer to the retained bytes. The final job status links to this history and keeps
the existing `recovered` disposition and previous failure class after recovery;
the successful attempt's own status has no inherited failure class.

Ordinary Codex attempts can retain `token_usage` from valid `turn.completed`
events in their status. See [per-attempt token usage](codex-providers.md#per-attempt-codex-token-usage).

Worker report excerpts and displayed Worker-result metadata are sanitized before
entering handoff/QA artifacts or their project `docs` mirrors. Recognized
Authorization records are removed as complete values, including scheme tokens,
Digest parameters, quoted/code/table forms and folded continuation lines, before
the excerpt limit is applied. Indented lines immediately following such a record
are treated conservatively as part of it; use a blank line to separate ordinary
report evidence. Metadata values are sanitized separately so later file/artifact
entries remain visible. This is bounded artifact redaction, not a general secret
scanner; it does not rewrite original Worker logs or previously stored artifacts.

Ordinary Codex jobs capture their permissions from the project's Team settings,
applicable Role override and confirmed task scope. Work shows the resolved
settings and any native approval observations for the attempt. Protected
correction uses its own task-bound policy. See [project task
batches](project-task-batches.md) and [candidate quality](project-batch-quality.md).

## Safety Boundaries

Worker backends must stay inside their approved scope.

Watch for:

- broad file changes outside the task,
- edits to CI or release scripts when not requested,
- changes to approval, ledger, or server-action code from a docs or UI task,
- deletion of untracked artifacts,
- self-review presented as final approval.

High-risk worker output should go through the project batch checks and review before
landing.

## Human Backend

The `human` backend is useful when GoodTeam should reserve a task slot and track
an expected artifact, but the actual work is done outside an agent CLI.

Use it for:

- manual QA notes,
- external account setup,
- design decisions that require founder input,
- actions that should not be automated yet.

A human backend result still needs an artifact or note so the ledger remains
auditable.

## Noop Backend

The `noop` backend should be used deliberately. It means no real work was run.

Do not use `noop` to mark implementation done. Use it to represent disabled,
parked, or intentionally skipped paths.

## Backend Selection Checklist

```text
Task is bounded.
Role is appropriate.
Backend mode is configured.
Doctor/readiness is clean for real backends.
Target repo path is correct.
Expected output artifact is clear.
Verification expectation is clear.
Worker result will be reviewed by an independent gate.
```

## Related Docs

- [`config-reference.md`](config-reference.md)
- [`operator-guide.md`](operator-guide.md)
- [`project-batch-quality.md`](project-batch-quality.md)
- [`testing-strategy.md`](testing-strategy.md)
