# Project Config Reference

GoodTeam project config files describe how GoodTeam should operate against a
specific target project. They are local-first: the committed reference template is
`projects/example.yaml`, while machine-specific project configs should usually be
copied to `projects/<key>.local.yaml` so private paths stay untracked.

This is a stable reference for the config concepts that exist today. For the
canonical example, keep `projects/example.yaml` as the source of truth.

## Config Lifecycle

```mermaid
flowchart TD
    Init[goodteam-os init]
    Template[projects/example.yaml]
    Local[projects/KEY.local.yaml]
    Discovery[Project config discovery]
    Doctor[goodteam-os doctor]
    Runtime[Project Work and task batches]

    Template --> Local
    Init --> Local
    Local --> Discovery
    Discovery --> Doctor
    Discovery --> Runtime
    Doctor --> Runtime
```

## Minimal Config

```yaml
name: Example App
key: EXAMPLE
model_profile: balanced
delivery_mode: custom
source_type: existing_project
repos:
  root: /absolute/path/to/your/repo
worker_backend:
  mode: fake
```

## Top-Level Fields

| Field | Required | Purpose |
| --- | --- | --- |
| `name` | Yes | Human-readable project name. |
| `key` | Yes | Stable project key used in routes, state, artifacts, and memory references. |
| `model_profile` | Usually | Model routing profile, such as `balanced`. See `models.yaml`. |
| `delivery_mode` | Usually | Delivery shape, such as `mvp`, `existing_project`, `feature_increment`, or `custom`. |
| `delivery_standards` | Optional | Project-specific quality standards written as nested key/value entries. |
| `source_type` | Usually | Whether the target is a `new_project` or `existing_project`. |
| `repos` | Yes | Named local repository paths GoodTeam may inspect or write. |
| `worker_backend` | Yes | Default worker backend mode. |
| `workers` | Optional | Per-role worker backend overrides. |
| `repository` | Optional | GitHub `OWNER/REPO` identity used to match Issue intake. `github_repository` is also recognized. With neither field, intake uses the registered repository's `origin`. |
| `providers` | Optional | Provider credential metadata for doctor checks. |

> `worker_backend` supplies the project default. Legacy per-role settings in
> `workers`, `worker_type_settings` and `role_model_overrides` seed the first
> Team state. Once it exists, Team owns the live per-role Worker and Manager
> settings and records changes in its audit ledger. Apply changes through Team,
> the Task Assistant, or `POST /api/projects/<key>/team/commands`.

Project configuration supports indented mappings, lists of scalar values and
flat bracketed lists. Quoting an item keeps a comma inside its value. Plain
scalars retain their spelling, including `false`, leading zeroes and `#`.
Put comments on their own lines.

## Identity Fields

### `name`

A readable name shown to operators.

```yaml
name: Example App
```

### `key`

A short stable identifier. Use uppercase or simple alphanumeric keys when
possible.

```yaml
key: EXAMPLE
```

The key is operationally important because dashboards, state lookups, memory, and
project-scoped actions can use it. Avoid renaming it after a project has active
state unless you intentionally migrate that state.

## Delivery Shape

### `delivery_mode`

Examples from the reference template:

```yaml
delivery_mode: custom
```

Known modes include:

```text
mvp
init_project
multi_service
static_site
cli_tool
library
data_pipeline
mobile_app
feature_increment
custom
```

Use `custom` when none of the named modes describes the target well enough.

### `delivery_standards`

Delivery standards are project-specific contract reminders.

```yaml
delivery_standards:
  standard_0001: Deliver a locally runnable first slice with documented setup and verification commands.
  standard_0002: Preserve the host project's existing contracts and include focused regression tests.
  standard_0003: Record rollout, rollback, and follow-up risks in the handoff.
```

They should be written as concrete expectations, not vague aspirations.

## Source Type

```yaml
source_type: existing_project
```

Use `existing_project` when GoodTeam is working against a pre-existing repo. Use
`new_project` when GoodTeam is expected to scaffold a new target.

## Repositories

```yaml
repos:
  root: /absolute/path/to/your/repo
```

`repos` maps names to absolute local paths. For most targets, `root` is enough.
For multi-service projects, split paths by service or surface when that makes
worker scope and evidence clearer.

Examples:

```yaml
repos:
  root: /absolute/path/to/app
```

```yaml
repos:
  docs: /absolute/path/to/app/docs
  backend: /absolute/path/to/app/server
  frontend: /absolute/path/to/app/client
```

Operator rules:

- Use absolute paths in local configs.
- Keep `.local.yaml` out of git when paths reveal private machine details.
- Confirm the dashboard project key before approving or dispatching work.

## Issue Intake and Batch Quality

`goodteam task enqueue <issue-url>` matches an open GitHub Issue to a registered
project and records the snapshot as a Manager conversation input. Review and
execution then follow the ordinary project task path. Repository merge rules
still apply to the actual Git delivery.

Configure host checks and independent review for a successful batch with
[`goodteam batch-quality`](project-batch-quality.md) and the original `run_id`.
`required_checks` and `delivery_contract` describe the retired Operator gate
and staging flow in historical configs. Use the batch's own acceptance
criteria and validation receipt to assess current delivery.

## Worker Backend

The global default is configured under `worker_backend.mode`:

```yaml
worker_backend:
  mode: fake
```

Reference modes:

| Mode | Purpose |
| --- | --- |
| `fake` | Credential-free deterministic smoke and first-run demos. |
| `anthropic` | Drives the `claude` CLI when Anthropic credentials are ready. |
| `codex` | Drives the `codex` CLI when Codex credentials are ready. |
| `codebuddy` | Runs ordinary Workers in isolated project batches. |
| `pi` | Drives an optional persistent Pi RPC session; `pi-rpc` is an alias. |
| `noop` | Produces no real worker execution. Useful for disabled paths. |

For a project without Team state, legacy per-role overrides live under `workers`:

```yaml
workers:
  ui: fake
  implementation: codex
  qa: fake
```

Anything omitted falls back to `worker_backend.mode`.

Use `goodteam-os doctor` after changing worker backends. Doctor reports missing
CLIs, missing credentials, or known auth traps before dispatch. For a project
configuration registered outside the workspace `projects/` directory, pass the
owning workspace explicitly so Doctor can resolve its Team state.

```sh
goodteam-os doctor --project-config /path/to/config.yaml --workspace /path/to/workspace
```

## Task Ledger

Work and Issue intake share the project's task ledger. File-backed projects
store it under `.goodteam/tasks/tasks.json` in the target repository. Projects
using PostgreSQL use the same document identity. Older configs may contain a
`task_backend` block from the retired external tracker integration.

## Providers

Project YAML `providers` entries supply metadata for `doctor` readiness checks.
Manage runtime connections and per-Agent defaults in [Settings](codex-providers.md).

```yaml
providers:
  anthropic:
    type: anthropic
    api_key_env: ANTHROPIC_API_KEY
    env_file: .env
```

Do not commit secrets. Reference environment variable names or local env files;
keep actual credentials outside version control.

## Config Safety Checklist

```text
Project key is stable and unique.
Repo paths point to the intended target.
Private machine paths live in .local.yaml.
Worker backend mode matches available credentials.
Doctor was run after backend/provider changes.
Delivery standards are concrete.
Confirmed tasks have concrete acceptance criteria.
No secrets are committed.
```

## Related Docs

- [`worker-backends.md`](worker-backends.md)
- [`operator-guide.md`](operator-guide.md)
- [`live-smoke-playbook.md`](live-smoke-playbook.md)
- [`testing-strategy.md`](testing-strategy.md)
