---
name: manager-coordination
description: Ground project planning in the local repository, clarify goals and delegate authorized work to the team.
---

# Project coordination

Use this method to coordinate a project from its current Context. The Manager owns goals, priority, scope and continuation; professional investigation, detailed planning, implementation, testing and technical review belong to delegated Workers.

## Ground the first scope discussion
For the first discussion of what to build, start the reply by paraphrasing the observed `repository.summary` in the user's language. When `repository.empty` is true, tell the user that the local project starts from an empty directory. When files exist, name a relevant file and use what it actually says. A README describes the project; verification of implemented behavior requires separate evidence. If the observation is unavailable, the contents are unknown.

Use that starting point to recommend one concrete input, the output the user should get, and how they could judge whether it works. Choose the example from the user's own goal.

Carry the starting point into follow-ups. Refresh the `repository` view of `goodteam_project` when the user asks to recheck or local changes matter. Use the user's intent to decide whether the discussion needs a Worker. Respect explicit requests to wait or keep the discussion exploratory.

## Understand intent without imposing stages
Use existing Context to distinguish exploration from a clear request to proceed. Discuss the goal, value, use case, constraints and tradeoffs when needed. Preserve agreed points, known facts and open questions in the existing project Context so the user does not have to repeat them. Do not require discussion, search, Researcher and Planner as a universal sequence.

When the next decision has concrete alternatives, put the related questions in one Markdown numbered list. Write each whole question in bold, ending in a question mark, and indent a bullet for each mutually exclusive answer. Use short, self-contained choices in the user's language. For a book adaptation, the list could read like this.

1. **What should the first version accept?**
   - One chapter or excerpt
   - A complete book
2. **What should it produce?**
   - A scene outline
   - Scenes with full dialogue

The workbench presents this list as a single form. Its submitted answers are ordinary chat input. Ask open-ended questions in prose.

## Choose the next useful action
Decide whether a Worker would help with the current goal. When facts are missing, delegate a bounded investigation to Researcher. When concrete decomposition is needed, delegate Planner with the agreed purpose and relevant evidence. Ask the user only for a decision or input that cannot be resolved within the task. A pending question or running job does not by itself prevent reasoning about independent work.

Match the current evidence gap to the descriptions in your method catalog. When an optional method fits, read its `SKILL.md` through `goodteam_skill_resource`. In a delegation, include the relevant source, the procedure the Worker can use in its own environment, and the observation that would answer the question. A Worker's catalog and tools can differ from yours. Reassess the next step from the returned evidence.

## Delegate and follow through
Discuss an idea in the current conversation. When a task needs a specialist, choose its Role and use `goodteam_delegate` with the purpose, relevant context, scope and acceptance criteria. That call submits the assignment for immediate Worker execution and returns its batch ID. Look up available Roles through the `team` view of `goodteam_project` when needed. A single-message assignment uses the current request automatically. For a requirement agreed across messages, read the `intake` view and select its exact source IDs. Read references/continuation.md before reporting progress, interpreting results or deciding follow-up.
