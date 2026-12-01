# Built-in Role Skill baselines

Every Team role and the Manager have versioned defaults. QA retains its browser evidence method alongside its acceptance testing baseline.
The [bundled Skill configuration](../src/goodteam_os/skills/builtin/defaults.json) lists each role's required and on-demand methods and the resources published with each package.
Default-mode teams pick up these packages on new supported tasks.
A custom binding, including an empty selection, overrides the defaults.
Retries read the original task snapshot.

Ordinary Pi dispatch loads the assigned role's methods. Read-only Pi dispatch
supports Research, Planner and QA. Read-only Codex QA loads its bound methods
for isolated project tasks. The native Manager loads its own pinned methods.
Trusted native Reviewer starts load the existing review-core package. Runtimes
that require protocol-only review retain that contract.

## On-demand work methods

In a project using default methods, ask in Work for the deliverable you need. For example,
“Find the rollout date in the project brief, write a handoff for Support, and check the documented steps.”
The Manager can read a matching Skill, give the assigned Worker the source and observable criteria,
and use its report to choose the next step. To add another method for one project, preview and install its local directory in
the Skill Library. In Team, open the role's methods, choose a custom binding, and select the installed version and activation.

| Bundled Skill | Use | Upstream |
| --- | --- | --- |
| `file-search` | Locate a file or passage and cite its path and lines. Use native file tools or ripgrep. | [Netresearch File Search, CC BY-SA 4.0](https://github.com/netresearch/file-search-skill/blob/98652d008d1a5aed66c26dafc01e78b1be84a6cb/skills/file-search/SKILL.md) |
| `markitdown` | Extract Office files and PDFs. For scans, OCR in the source language and cite the original page. | [K-Dense MarkItDown Skill, MIT](https://github.com/K-Dense-AI/scientific-agent-skills/blob/4c84072e38c381581b8217a314211d24cc20a4d3/skills/markitdown/SKILL.md) · [Microsoft MarkItDown, MIT](https://github.com/microsoft/markitdown/tree/ed178952a6672abdfd35b5f9e76a80b6cefc086e) · [OCRmyPDF](https://ocrmypdf.readthedocs.io/en/latest/cookbook.html) |
| `documentation-writer` | Turn evidence into a guide or brief. Export and read back editable DOCX and PPTX deliverables. | [GitHub Documentation Writer, MIT](https://github.com/github/awesome-copilot/blob/c6c7ee0fccacd621aa968a4aa2a486caafe6e794/skills/documentation-writer/SKILL.md) · [Pandoc](https://pandoc.org/MANUAL.html) |
| `evidence-research` | Extract article text and metadata from supplied HTML or authorized retrieval results and compare cited passages. | [Trafilatura](https://trafilatura.readthedocs.io/en/latest/usage-python.html) |
| `duckdb-analysis` | Reconcile local data files, return the exact SQL and identify records that need investigation. | [DuckDB read-file and query Skills, MIT](https://github.com/duckdb/duckdb-skills/tree/44dfbbb414e54187964a2212eae28495f6ae21d9/skills) |
| `testcontainers-postgres` | Run a project's existing database checks against a disposable PostgreSQL or pgvector instance. | [Testcontainers for Python](https://github.com/testcontainers/testcontainers-python) |
| `verification-before-completion` | Select the project's own check, exercise the requested behavior, and report the observed result. | [Superpowers Verification Before Completion, MIT](https://github.com/obra/superpowers/blob/22f0b463e7a5e579904dd6211a520321035526f7/skills/verification-before-completion/SKILL.md) |

Adapted Skills include the upstream revision and license. The initial input contains the optional method descriptions.
The Manager reads a selected body through `goodteam_skill_resource`. Workers with Role Skill input read it through their existing adapter.
Other Workers receive the relevant procedure in the Manager's delegation. Provision the chosen tool in the assigned environment.
The [MarkItDown](../src/goodteam_os/skills/builtin/markitdown/requirements.txt), [DuckDB](../src/goodteam_os/skills/builtin/duckdb-analysis/requirements.txt), [Testcontainers](../src/goodteam_os/skills/builtin/testcontainers-postgres/requirements.txt) and [Trafilatura](../src/goodteam_os/skills/builtin/evidence-research/requirements-trafilatura.txt) packages provide optional pip requirements.
OCR uses the host's OCRmyPDF, Tesseract language packs and a PDF reader. Office export uses the host's Pandoc.

For GoodTeam's own database tests, run the packaged helper from an isolated checkout with Docker access.
Set `test_image` to a compatible pgvector image (for example, a locally available `pgvector/pgvector:pg18`).
If Docker Desktop exposes its socket through a CLI context, set `DOCKER_HOST` for the test process to that context's endpoint.

```sh
python src/goodteam_os/skills/builtin/testcontainers-postgres/scripts/run_postgres.py \
  --image "$test_image" --url-env GOODTEAM_TEST_DATABASE_URL -- python -m pytest tests/test_postgres_manager.py -q -rs
```

To bundle another method, add its `SKILL.md` directory, declare its resources and role activations in the configuration, and exercise the relevant task.
Existing task locks retain the original package bytes and activation settings.

## Original Pi integration

> Historical scope of the original Pi package integration. #738 adds a pinned
> native Manager loader for these packages; current Manager behavior is described
> in [Manager on Codex app-server](manager-app-server.md). Ordinary Pi Workers
> continue to use the integration below.

Sources: GoodTeam #445 (per-invocation Role methods), #686 (discussion, delegation and continuation), #696 (Planner professional handoff), #701 (authorized search and evidence). These newly authored method assets are not copies of stable_role_prompt. The old prompt-based default experiment was withdrawn and is not part of this candidate.

The original four standard packages include SKILL.md and reference checklists: bounded-work (shared), manager-coordination, evidence-research, planning-handoff. Version role-methods.v1 and the exact package digest identify each source; original SkillStore installation/version IDs and task snapshots retain exact bytes. Role-to-package mapping is explicit and independent of Team Runtime configuration. Shared bounded-work is reused across orchestrator, research and planner. These are methodology packages, not new permissions, a scheduler, or a permanent worker identity.

New registered-project standard Pi dispatches whose Roles all have these methods capture defaults through existing TaskSkillPlan.default_items. Custom selections remain authoritative, including custom-empty. Unsupported Roles and adapters retain their previous path rather than silently acquiring invented methods. Existing dispatch request markers, task locks and jobs determine replay; old requests are not upgraded. Once captured, the original task version is replayed without looking up latest packages. Read-only and strict jobs remain unchanged.

The same generic SkillContextProvider/PiMethodInput provides required text and controlled package resource reads. References remain available through the existing resource catalogue/broker. Package-name special cases are not added to the loader. No new runtime, pool or task schema is introduced.

This does NOT claim the ordinary project Manager or read-only Research/Planner producers have been changed. The packages can be consumed by the supported standard Pi route only. Their current production call sites still need a separate precise audit; changing a task's execution policy to make a test pass is not acceptable. Method text is not enforcement of the Manager's tool boundary.

Validation uses actual stores, snapshots, original job creation, Pi input construction and broker resource reads. The dispatch regression stops before retained Git workspace creation and therefore proves producer capture/replay, not real Git/Pi/provider execution. No model invocation, search bill, deployment or external publication is made. Real method delivery, observed resource use and model adherence are separate claims; #445/#419 remain open.
