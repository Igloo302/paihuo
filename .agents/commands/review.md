# /review — Independent blind review

Review the current diff against the approved plan and done_when items.

1. Reviewer gets only: the plan/spec, the git diff, and the acceptance
   checklist. Never the builder conversation history or its defense.
2. Use a fresh read-only subagent/session when the host supports it.
   If it does not, say so plainly; never role-play self-review as
   independent.
3. Output: verdict, P0/P1 list with file:line evidence, uncovered
   done_when items. P0 must be zero before delivery is claimed.
4. Run the deterministic checks first (verify script on added diff
   lines; state-gate for UI files) and include their JSON summary.
5. `build <-> review` rework is capped at **2 attempts** (beyond that,
   close `stopped:escalated`). Plan/Spec defects return to `/plan`.
