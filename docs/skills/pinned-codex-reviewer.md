# Pinned Codex Reviewer candidate (#440 / #445, after #467)

Status: **concrete adapter implementation; native/live acceptance NOT RUN**.
This continues the existing Reviewer, not a new Agent runtime, gateway, Skill
source, Role migration, RFC or deployment. The ordinary product composition
still has no admitted provider/host authority and stays closed. Do not close
#440/#445/#446 or describe this change as a usable live custom-Skill review.

## Existing execution path, not an independent parser

`WorkerJobStore.run_job` keeps original task/snapshot/publication/revocation
preflight. Its existing Reviewer selector now selects `PinnedCodexReviewRuntime`
when **server composition** supplies a `CodexReviewAdmission`; otherwise it
retains `ClosedReviewRuntime`. Job/Team JSON, a package, environment variable,
credential path, or a saved `verified=true` file cannot supply this dependency.
The internal construction is `WorkerJobStore(root,
codex_review_admission=operator_owned_admission)`; normal web/CLI construction
without that independent dependency does not gain native permissions.

The adapter reuses `SkillContextProvider`, the locked report protocol and exact
Git source bundle, `ReviewProcess`, `ReviewResultStore`, cancellation and retry.
It creates no substitute result, does not copy current Team methods, and never
changes approval, merge, deployment or memory-writeback state. It uses generic
`codex exec`, not `codex exec review` and its vendor review methodology.

## What is implemented

- Linux ARM64 Codex identity is supplied by the independent server-side
  admission. The exact observed version and binary SHA-256 are bound to the
  session and checked by the container guard before execution. This does not
  make an unverified binary or a saved configuration an admission authority.
  The command uses strict config, a fresh ephemeral session,
  JSONL, ignored user config/rules and explicit model. Required content and
  original task/source data remain complete; oversized input fails, not trims.
- Explicit config disables bundled instructions, plugins/hooks, additional
  agents, MCP orchestration, remote model discovery, browser automation and relevant
  optional services. Config is checked against the pinned source schema. That
  check is **not** proof the native installed CLI or its isolation works.
- A standalone adapter pre-exec guard checks Linux/aarch64, UID/GID65534,
  physical read-only image/input filesystems, the actual executable digest and
  root ownership, a fresh exact environment and absent native config/discovery
  roots. It then execs only the pinned CLI. It emits no synthetic PASS/events.
  Guard source is included in the configuration digest. Reviewed `SKILL.md`
  remains source data under `sources/base` or `sources/head`, not a discovered
  method. Static checks alone do not eliminate prompt injection or prove the
  native inventory, explicit invocation and escaped-descendant cases.
- Only a fresh input directory is mounted read-only at `/review`. Operator,
  source checkout, credentials, host HOME/config and Docker socket are not
  mounted. Inputs are0444/directories0555 for container UID access beneath an
  unmounted0700 Operator parent. Stored package scripts are nonexecutable;
  this alone **does not** prohibit interpretation by a shell/interpreter.
  Separately authorized script/tool restrictions still require native admission.
- The concrete container uses an exact existing image and provider bridge and
  container identities, no pull/build, no host network/privilege,
  cap-dropALL/no-new-privileges, deny-default pinned seccomp, user65534,
  read-only root, bounded tmpfs/PIDs/memory/swap/CPU, no healthcheck/restart/log
  persistence. Docker provides DNS and network routing. A Reviewer using an
  existing internal provider bridge also joins Docker's default bridge before
  launch. Its model requests still use the admitted provider alias and IP. Complete
  actual inspect payloads are checked before attachment. Docker sends the JSON
  seccomp contents, not the client's profile filename, to its daemon.
- Prospective context/name is durably recorded before create; exact ID/name/
  image/owner are checked before cleanup. Create timeouts resolve only that
  owned name. `docker start --attach --interactive` uses the existing bounded
  parent transport. After its normal/error exit, the adapter stops the exact
  owned container if necessary, verifies stopped/PID0, removes it, checks
  absence, and retires the provider context **before** accepting any report.
  Uncertain engine/route retirement remains stopping, with no report or retry.
  A daemon permission error is not a reason to change host permissions.
- The first admitted execution pins the native contract to the original
  TaskSkillLock in protected Operator storage. New contexts/retries cannot
  silently change image, guard, network/provider policy or model. This is a
  runtime pin at first admission, not a claim those fields existed in older
  task-start records. Existing saved results recover without reacquiring a
  provider route or launching another process. Changing the guard or the
  selected binary changes the task binding; an existing binding cannot silently
  continue with a different contract. Interrupted native containers are not
  automatically reattached; uncertain state remains blocked.

## Preparation failure and recovery

Reviewer ownership is now persisted before `CodexReviewAdmission.acquire`, not
only before container creation or report preparation. A lost acquisition reply,
unconfirmed unstarted-route retirement, or crash before `attempt.json` exists
must preserve an unresolved context and prevent a second reservation. A fresh
Worker object, default server construction, overlapping dispatch or a retry
with another Worker ID cannot erase that uncertainty. No model is launched to
"test" whether the earlier route has stopped.

An explicit replay is possible after the owning parent successfully retires a
conclusively unstarted lease. Its protected retirement receipt is bound to the
exact preparation, snapshot and context; it is not a public admission flag and
cannot itself retire an external provider route. Existing begun-attempt report,
cancellation and recovery semantics are unchanged. Unresolved acquisition still
requires actual operator/provider reconciliation; this change does not invent
an authorized provider implementation or enable normal Web/CLI dispatch.

## Resource-read evidence

The decoder requires paired native `command_execution` start/completed events
with stable item IDs and commands. Only a successful exact
`cat -- /review/methods/<skill_id>/<relative-path>` (optionally one non-login
bash/sh `-c` wrapper) with complete output equal to the locked package resource
is recognized. Prose/JSON inside an agent message is not an event. Aliases,
shell expressions/substitutions, relative paths, multiple files, login shells,
unknown binaries and truncated/normalized output remain unobserved. The
historical decoder remains tied to the exact binary and source schema for which
it was designed; this does not prove live model conformance. Another admitted
binary cannot produce resource-read witnesses without independently established
event-protocol evidence.

Receipts bind item IDs, both event hashes, transcript hash, context/session,
Skill/version/package/resource digests and byte count. They contain **no method
body**, credentials or physical Operator path. They are written with the
immutable report outcome, recovered with it, and checked against the original
package bytes on reads. Cancellation excludes late reports and their receipts.
A collapsed execution-detail section shows narrow receipt identities; frontend
rejects mismatched context/method/session receipts. No resource-read chat spam.

The exact byte match is evidence of returned resource content, **not model
comprehension, adherence, report correctness, script execution or live Runtime
conformance**. Fixture provenance is preserved on every receipt and in the UI.
Reads from a failed/unfinished stream are not promoted into completed-report
receipts. `content_delivered` is complete transport input delivery, not proof of
provider submission; such a witness still needs the actual admitted route.

## Admission dependency is intentionally not invented

`CodexReviewAdmission.acquire/check/finish` is a typed **internal dependency**,
not a production implementation supplied by this change. It must independently
validate the actual image/binary/platform, native discovery, confidentiality,
write restrictions, whole-container/escaped-descendant containment, allowed
model/provider route, request/spend reservations and current revocation. It must
reject unknown prices/limits before forwarding; timeouts/output bytes and
`request_max_retries=0` do not cap request count or money. Authentication stays
outside the Worker. No new proxy/service is built to simulate a missing approved
provider path, and no unrelated credentials are read.

An existing approved provider implementation and its integration into normal
server startup are **still missing**. Merely writing an implementation that
returns a lease or `verified_runtime` is not sufficient admission. The included
test authority always returns `contract_fixture` and is not product-registered.

## Verification and observed environment

Exact-source base: `4103f1114199e1c218fb50b0b61376a414aa6add`.

The new tests exercise the real Worker selection, task/content/staging, real
bounded constant child, strict native-shaped events, report/API persistence,
old-result recovery and failed cleanup. Docker inspect/create/stop responses are
scripted, and the attached executable is **not Codex**. Negative tests cover
foreign contexts/methods, changed runtime pins, stale resource digests, corrupt
receipts, wrong mounts/UID/network/DNS/policy, wrong owners, uncertain termination
and unadmitted execution. Browser fixtures use the same concrete adapter with
that explicitly labelled scripted daemon, not a public Runtime switch.

This session's read-only environment attempts are separate from product CI:

- Source capture `35891473495` verified exact main source and named tools.
- Pinned upstream capture `35891752435` used source
  `be2951ea34f0d295ed0becf97079f92fa5f6950e`. The existing x64 CI runner has
  `/usr/bin/docker`, but `docker version` returned permission denied at the local
  daemon socket. No sudo, group, socket, daemon or host-policy change was made.
- Separate hosted ARM64 channel `35892181254` failed before any job steps were
  reported. Its failure cause was not available in returned evidence; do not
  label that a native Codex failure or assume a billing diagnosis.
- The43 selected generated config fields validate against the pinned upstream
  JSON schema (SHA256 `786fee5181619dc73963f7544fa6afe8364236392d999df92d3dd6b3a8c8ac70`).
  Neither source/schema inspection nor mocked inspect responses are native
  ARM64/Docker execution evidence.

Exact final-head product CI, full backend, frontend and browser results belong
in the PR, including any failures. Native ARM64 execution, native discovery and
egress controls, escaped descendants, provider accounting and real custom-Skill
model acceptance remain **NOT RUN / unverified**. #440's nine earlier helper
checks are not substituted for these missing observations.

## Primary sources

- [Pinned Codex exec CLI](https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/exec/src/cli.rs)
- [Pinned exec events](https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/exec/src/exec_events.rs)
- [Pinned config schema](https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/core/config.schema.json)
- [Pinned native roots](https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/ext/skills/src/host_roots.rs)
- [Pinned extension discovery requirement](https://github.com/openai/codex/blob/be2951ea34f0d295ed0becf97079f92fa5f6950e/codex-rs/ext/skills/src/extension.rs)
- [Docker seccomp profile handling](https://docs.docker.com/engine/security/seccomp/)

## Direct dispatch continuation

The existing `dispatch` route now preserves a server-owned
`CodexReviewAdmission` from `cli.main(..., codex_review_admission=authority)`
through `dispatch_tracks` and its executor thread to `WorkerJobStore`. This is
ordinary application code, not a replacement test dispatcher. The dependency
is validated before task capture. It is not serialized into the task, loaded
from a package/import path, or enabled by a CLI/JSON `verified` switch.

For the single exact-source Codex track, `--review-model` records the explicit
model together with `--review-base`, `--review-head` and `--task-id`. An admitted
Codex dispatch without a model is rejected before task creation or acquisition.
An explicit model selects no credentials and grants no provider permission.
Exact-source dispatch also rejects post-review shell verification at the
service boundary, not only in argparse's caller.

A valid saved advisory report is returned inline as `jobs[].review`, after
`ReviewResultStore.detail` revalidates its original task/snapshot/source binding.
The job retains status/outcome `review_received` and appears in `reviews`, not
in the legacy `ok` list. `all_ok` describes **dispatch delivery**, not review
approval: a report containing findings may be delivered successfully. No gate,
merge or deployment is changed. The verification result is `passed: null`,
`skipped: true`, reason `advisory_review`; no shell/test pass is invented.
Locked Reviewer results do not advertise a mutable `result.md` or attribute
unrelated working-tree edits to a read-only review. Missing/corrupt receipts,
invalid source evidence and uncertain cleanup remain unsuccessful deliveries.
A repeated identical direct task recovers the saved report without acquiring a
new provider context; changing the model requires a different task request.

The tests exercise the CLI parser, dispatch/Worker path and real HTTP controls
with an explicitly scripted daemon and bounded Python child. They do not
establish native Docker/Codex execution. **Production provider/host authority is
still unimplemented and not registered by the stock CLI or managed service.**

Server-side embedding startup can supply an existing `CodexReviewAdmission` object
to `cli.main(..., codex_review_admission=authority)` for `dispatch` or `serve`,
or directly to `web.serve(..., codex_review_admission=authority)`. The Web instance
carries that dependency to queued Reviewer run/retry and exact locked-source retry;
each Worker still acquires and rechecks its own fresh context through the
existing runtime. Server construction does not acquire a provider route.
Retry keeps the original source, request, model and method versions. Reports
remain advisory, with fixture provenance preserved and approvals unchanged.
Queued run/retry owns the existing project workflow guard from current-run
validation through execution or retry creation. Concurrent termination/start
cannot replace that run; busy requests are rejected. Cancellation stays outside
the workflow guard so a running review can still be stopped.
Automatic workflow execution and managed process restart/supervision do not yet
compose this dependency. No object is retained in a process-global registry.

This seam does not discover, construct or approve a provider. The current
`providers` configuration describes readiness (`type`, `base_url`,
`api_key_env`, `env_file`), not a reservation/revocation API. Completing #445
requires the actual authorized service and its documented model, request and
spend reservation/limit and context-retirement operations, alongside verified
host containment. A Responses-compatible URL or API key alone does not supply
that authority. No CLI/JSON `verified` switch, module path or Skill directive
can replace it. Missing admission still blocks before external invocation.

## Local host continuation

The local engine now supports Linux's fixed `/usr/bin/docker` and
`/var/run/docker.sock`, or macOS Docker Desktop's application binary and the
OS account's `.docker/run/docker.sock`. It does not select a daemon through
`DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `HOME` or `PATH`. Each operation
still uses the private empty Docker configuration and the existing container
inspection, ownership and confirmed-removal checks.

`scripts/codex-review/Dockerfile` builds the selected Linux ARM64 filesystem with
an independently verified runtime included in the image. Supply a clean build
context containing only the verified package's `runtime/` tree, including its
executable `codex-resources/bwrap`; build with `--platform=linux/arm64
--pull=false --build-arg CODEX_BINARY_SHA256=<verified-sha256>`.
The build argument is a byte-identity check, not runtime admission. The final
stage clears inherited image environment metadata and
entrypoints. An ordinary Node image's `NODE_VERSION` and `YARN_VERSION` are
rejected by the existing image policy. Preserve executable resource modes:
removing bwrap's executable bit prevents the native sandbox from starting.

On 2026-09-24, actual Docker Desktop 29.4.1 / Linux ARM64 checks ran against
image `sha256:28413ea69cbdff0d36aeaaa5505495e94db3546eed82fffd518001cb29320f71`
with the existing experimental seccomp candidate
`sha256:73ff5e897ffba5261601f8254e05eda24ad8acbc946d6e652242efab5ac894b9`.
The production container creation/inspection/cleanup code was exercised with
three fixed no-model commands: guarded Codex help, native Codex sandbox reading
exact sample source/resource bytes and rejecting writes, and termination of a
`setsid` descendant that ignored SIGTERM. All three completed with confirmed
container removal. Only generated inputs were mounted; the isolated internal
network contained an inert sleep process, not a provider. Temporary containers
and that network were removed. The derived image and local evidence are retained.

These checks establish the tested local execution behavior. They do not establish
provider-only routing, request/spend enforcement, native model-driven discovery
or a real report. No provider credentials were read and no model was called.
The concrete provider authority and normal startup registration still require
the operator to identify the approved existing service and its management API;
no provider API contract or permission is inferred from an installed container.
