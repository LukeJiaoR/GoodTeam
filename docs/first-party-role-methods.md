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
| `markitdown` | Extract a local PDF or Office document and trace a finding to a heading, page or worksheet. | [K-Dense MarkItDown Skill, MIT](https://github.com/K-Dense-AI/scientific-agent-skills/blob/4c84072e38c381581b8217a314211d24cc20a4d3/skills/markitdown/SKILL.md) · [Microsoft MarkItDown, MIT](https://github.com/microsoft/markitdown/tree/ed178952a6672abdfd35b5f9e76a80b6cefc086e) |
| `documentation-writer` | Turn evidence into a guide, reference or brief for a specific reader. | [GitHub Documentation Writer, MIT](https://github.com/github/awesome-copilot/blob/c6c7ee0fccacd621aa968a4aa2a486caafe6e794/skills/documentation-writer/SKILL.md) |
| `verification-before-completion` | Select the project's own check, exercise the requested behavior, and report the observed result. | [Superpowers Verification Before Completion, MIT](https://github.com/obra/superpowers/blob/22f0b463e7a5e579904dd6211a520321035526f7/skills/verification-before-completion/SKILL.md) |

These adaptations ship with their upstream revisions and licenses. The initial input contains the optional method descriptions.
The Manager reads a selected body through `goodteam_skill_resource`. Workers with Role Skill input read it through their existing adapter.
Other Workers receive the relevant procedure in the Manager's delegation. File tools, converters and test runners must be available in the assigned environment.
The MarkItDown package includes a [requirements file](../src/goodteam_os/skills/builtin/markitdown/requirements.txt)
for provisioning its local Office and PDF converters.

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
