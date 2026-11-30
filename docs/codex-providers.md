# Shared API providers in GoodTeam

## Configure connections

Open **Settings → API providers** and add the service's name, Base URL and API key.
Choose its native API protocol. For a gateway, expand **Additional compatible
protocols** and select the other protocols served at that address.
OpenAI endpoints usually end in `/v1`. For an Anthropic or Gemini service, enter
the service root or gateway prefix. GoodTeam appends the appropriate API path.

**Fetch models** lists model IDs using the selected protocol. **Test protocol**
sends one short generation request with the selected model and checks the native
response format. Run it for each protocol you intend to use. Listing models alone
cannot distinguish OpenAI Responses from Chat Completions. The check can incur a
small provider charge. It runs only when requested. The choices saved on the
connection are the operator's declarations.

In **Settings → Agents**, select a compatible provider for each Agent, enter its
default model, and save the selection. **Use local configuration** uses the
Agent's existing login and settings. A multi-protocol gateway uses one shared key
and address. Each Agent uses the provider's native protocol when it supports it.
Otherwise it selects the first compatible gateway protocol in the order below.

| Agent | Native protocols in preference order |
| --- | --- |
| Codex | OpenAI Responses |
| Claude Code | Anthropic Messages |
| CodeBuddy | OpenAI Responses, OpenAI Chat Completions |
| Gemini CLI, Antigravity | Gemini API |
| OpenCode | OpenAI Chat Completions, OpenAI Responses, Anthropic Messages, Gemini API |
| Pi | OpenAI Responses, OpenAI Chat Completions, Anthropic Messages, Gemini API |

New Codex and CodeBuddy selections also configure new turns of the corresponding
project Manager. Existing Worker-only defaults retain the native Manager login
until the operator saves the selection in Agents. Protected Reviewer and
correction runs use their separately admitted connections.

**Settings → Team and execution** opens the current project's role, Worker and
Manager controls. From workspace Settings, select a project to open its team.
**General** contains appearance, language and motion. **Memory retrieval** selects
an embeddings service independently. **Usage** shows the token counts ordinary
Codex jobs report.

## Execution and compatibility

An ordinary job captures its provider ID, revision, native protocol and any
Agent-specific model default. Project and Worker model overrides take precedence.
Retries reuse the captured reference. Key rotation on that provider applies
at the next ordinary Worker launch. Removing its bound protocol or deleting its
provider prevents launch. Previously queued local jobs retain local execution.
Version-one Codex and Pi records retain their provider and model settings.

Place a translation gateway in front of a service when a client needs a different
wire protocol. Add the gateway URL and key to GoodTeam, then test the protocol
exposed to the client. Native connections avoid translation differences in tool
calls, streaming and reasoning. [LiteLLM client compatibility](https://docs.litellm.ai/docs/proxy/client_setup/overview)

## Persistence and credential boundary

- Provider settings, selected connections and API Keys are PG JSONB documents in
  the existing `state_documents` table. The operator-state path ending in
  `providers/connections.json` is a document identity, not a local credential file.
- Usage observations use `provider_usage` in the same database/schema and pool.
  They are scoped to the operator-state identity, matching the provider settings.
- Writes use the existing PG lock/transaction and backend-binding mechanism.
  There is no new JSON/SQLite fallback. Without PG, this feature is unavailable;
  previous local Codex behavior remains available on an unmigrated installation.
  A missing DB configuration on a bound store fails closed.
- API reads expose `has_api_key`, never the saved value. An omitted key on edit
  preserves it only when the normalized API base URL is unchanged. A new URL
  uses an explicitly supplied key or makes an unauthenticated model discovery
  request. Saving a new URL without a key clears the old key where keyless
  operation is supported. An explicit empty value removes the key. Keys are passed in a dedicated
  child-process environment variable, never command arguments or job metadata.
  Provider keys are redacted from captured output; the existing database
  environment filter still removes controller DB credentials from Workers.
- Configuration and model-fetch POSTs require the local GoodTeam origin and
  JSON content type. Model requests have a timeout/response limit and reject
  redirects rather than forwarding credentials to another endpoint.

## Usage semantics

Ordinary Codex execution uses `--json` and retains its existing final-message
file. Each actual invocation records its `turn.completed` usage in PG, including
retries and completed turns before a failure/timeout. Input, cached input and
output are shown by provider/model. Total = input + output; cached input is a
subset of input. Missing usage is unknown, with reported/total invocation counts.
A telemetry persistence failure is recorded in the job result and cannot turn a
completed model call into a retry.

The feature does not import historical Codex sessions, collect separately
admitted review-runtime streams, infer charges or enforce a token/spending cap.

## Verification

The PostgreSQL provider tests cover native protocol matching, per-Agent models,
key isolation, Manager selection and two consecutive project iterations.
The Settings browser test saves one gateway, checks a model response, assigns
different Agents and reloads their selections. Native smoke checks used isolated
CLI homes and a loopback service returning synthetic streaming replies for all
seven clients. Codex app-server and CodeBuddy ACP also completed Manager turns
through their selected connection.

### Earlier Codex verification

Tier: **control plane**, because connection identity and credential propagation
reach Worker execution. All PG and browser runs use a disposable PostgreSQL
container and isolated workspaces, with synthetic credentials.

- `tests/test_providers.py`: four representative checks for PG restart/revision
  and secret boundaries, authenticated model discovery/redirect rejection,
  subprocess connection pinning/retry/unknown usage (including an inherited
  relative Codex model catalog), and the existing two-round project pick →
  execute → verified delivery → pick-again path with a PG provider.
- Native `codex-cli 0.164.0` smoke against a loopback Responses fixture: one
  authenticated request with the configured model; observed input 10, cached
  input 2, output 3, total 13, recorded in PG. No paid model was invoked.
- Settings component test covers fetch/select/save/activate/edit while preserving
  an undisclosed key. Browser smoke covers actual PG persistence, saved-key model
  discovery, reload, cross-origin/content-type rejection and a 390px viewport.

Local verification commands and observed results (Node 24.22.1; disposable PG
configured through `GOODTEAM_TEST_DATABASE_URL` or the browser's
`GOODTEAM_DATABASE_URL`):

| Command | Result |
| --- | --- |
| `PYTHONPATH=src .venv/bin/python -m pytest tests -v --tb=short --durations=10 -o faulthandler_timeout=90 --junitxml=/tmp/goodteam-provider-backend-final.xml` | 421 passed in 687.45s; 8 multiprocessing fork deprecation warnings |
| `cd frontend && npm test` | 12 Node tests and 313 Vitest tests passed |
| `cd frontend && npm run lint && npm run build` | Passed; existing bundle/dynamic-import warnings |
| `cd frontend && npm run test:e2e -- providers.spec.js` | 1 PG-backed browser smoke passed |
| `PYTHONPATH=src .venv/bin/ruff check src/goodteam_os tests/` | Passed |

GitHub Actions remain owner-paused; no remote CI, paid-provider integration or
deployment was performed. The native CLI smoke used a loopback fixture instead
of a live commercial provider.

These tests preserve the existing project-iteration contract; they are not new
real-model semantic acceptance or completion of the repository's #419 goal.

### Legacy retry correction (2026-11-07)

On base `d4ddab5`, the shared legacy retry input list omitted
`provider_connection`, and `WorkerJobStore.create_job` always captured the active
provider. Both `_replay_legacy_manager_request` and `create_reviewer_retry`
therefore sent the original context through the newly selected connection.

The correction adds that field to the existing replay contract and distinguishes
an omitted new-job binding from an explicit replayed binding, including `null`.
Historical missing bindings normalize to `null` only in the legacy loader.
Protected Skill inputs retain their existing request shape and admission path.

`tests/test_retry_provider_binding.py` uses real offline CLI subprocesses for
both retry routes, covering managed, explicit local and historical connections.
All six cases failed on the original source with the new provider observed at
the subprocess boundary. The corrected cases also check captured context,
idempotent replay, unchanged original metadata, new-job provider selection and
pre-invocation rejection of edited/deleted original connections.

The native `codex-cli 0.164.0` smoke uses disposable PostgreSQL, an empty native
home and a loopback Responses fixture. Initial Manager/Reviewer requests fail
against A; after activating B, both retries succeed against A with A's synthetic
credential. All four observed requests target `/A/v1/responses`. No paid model
or real project data is used. The existing PG-backed two-iteration test remains
the pick → execute → learn → pick-again regression; synthetic model responses do
not establish autonomous real-model acceptance.

Verification tier: **control plane**. Commands below ran on this correction over
base `d4ddab5e35bb528b04261d51b7827de4233e8e29`, using disposable PG and Node
24.22.1 where applicable:

| Command / evidence | Result |
| --- | --- |
| `PYTHONPATH=src .venv/bin/python -m pytest tests/test_retry_provider_binding.py tests/test_providers.py tests/test_manager_execution.py tests/test_review_capture.py -q --tb=short` | 13 passed |
| `PYTHONPATH=src .venv/bin/python -m pytest tests -q --tb=short --durations=10` | 429 passed in 741.61s; 8 existing multiprocessing fork warnings |
| `PYTHONPATH=src .venv/bin/ruff check src/goodteam_os tests/` | Passed |
| `cd frontend && npm run test:unit -- src/features/settings/ProviderSettings.test.jsx src/features/team/AssistantRuntimePanel.test.jsx src/features/reviews/ReviewPage.informed.test.jsx` | 14 passed |
| `cd frontend && npm run lint && npm run build` | Passed; existing bundle/dynamic-import warnings |
| Native Codex + PG + loopback fixture described above | Both retries used A after selecting B; zero requests to B |

Browser E2E was not repeated because this correction changes no UI/API contract;
related component checks were run. Paid-provider compatibility was not exercised.
GitHub Actions remain paused; no candidate publication, remote CI, merge or
deployment is part of this verification.

## References

- OpenAI Codex advanced configuration: https://developers.openai.com/codex/config-advanced
- OpenAI Codex configuration reference (`wire_api = "responses"`): https://developers.openai.com/codex/config-reference
- CC Switch provider management and model-fetch behavior: https://github.com/farion1231/cc-switch
