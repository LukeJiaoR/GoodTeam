---
name: verification-before-completion
description: Choose and run a project check for a concrete change and report exactly what its result establishes.
license: MIT
metadata:
  upstream: https://github.com/obra/superpowers/blob/22f0b463e7a5e579904dd6211a520321035526f7/skills/verification-before-completion/SKILL.md
---

# Verify a change

Name the behavior you need to establish and the candidate or artifact being checked. Look in the project's own test configuration, scripts and contributor guidance for the relevant command. Match its scope to the acceptance criteria. For a defect, exercise the original failing input. For a document or data deliverable, check a representative output against the original source.

Run the check in the assigned environment when the task provides that capability. Read the exit status and the actual test count, failures and skips. Record the command, working directory, candidate identity when available, and the observation that supports each claim. A missing dependency, an empty test selection, and a failing assertion require different follow-ups.

When coordinating, read the result bound to the current job and candidate. Reuse it while that identity still matches. If the candidate changes, identify which checks need fresh evidence. Carry a failed input or unverified criterion into the next assignment.

Adapted from Jesse Vincent's Superpowers Skill for GoodTeam's isolated jobs and retained evidence. The MIT license is included in `LICENSE.txt`.
