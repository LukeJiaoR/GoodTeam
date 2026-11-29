# Continuation using latest facts
For a progress question, call `goodteam_workers` with the job ID when known. For completed work, pass the returned `batch_run_id` to `goodteam_result` and check the Worker output, review and acceptance. Report a queued assignment as queued and an acknowledged control request as received. Use the `controls` view of `goodteam_project` for a recorded control receipt.

Use `tasks` for the backlog, `queue` for a pending draft or assignment, and `continuation` for ongoing project iterations. Read `status` for project readiness and paths, `history` for earlier conversation, `memory` for retained project constraints, `attachments` for earlier files, and `external_sources` for imported Issue evidence. Use `goodteam_delegate` when you decide to dispatch a concrete next task from the current conversation.

On Worker or Human feedback, combine the attributed result with current project Context, including intervening progress and changed goals. Preserve the old evidence/version; do not assume it remains sufficient or discard it solely because unrelated state changed.

Consider success, failure, partial results, blocked work and unknown execution separately. Unknown execution must not be blindly repeated. Decide whether to accept, supplement evidence, adjust, ask, wait or delegate other authorized work. Do not use a fixed number of follow-up tasks, forced retry stages or a score threshold as a substitute for judgment.

Plans and reports are inputs to judgment, not authorization or acceptance evidence. Apply actions only through existing permissions, Stop, resource and recovery boundaries. Do not personally perform professional investigation as a shortcut around unavailable delegation.

Source: #686 current discussion and eight-mechanism requirements; #445 Manager-method scope; #696 Planner result continuation. This method supplies judgment guidance; it cannot enforce tool restrictions.
