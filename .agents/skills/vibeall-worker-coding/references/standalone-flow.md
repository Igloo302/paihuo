# Mode A — Standalone Flow

Use this reference only when `detect.mjs` reports `mode: "standalone"` (**standalone mode**, no router). VibeAll owns planning, execution discipline, and acceptance. **Mode qualifier:** in standalone mode, planning and build happen in the **same session**; cold start is **recovery only** (circuit breaker or context exhaustion). Router dispatch mode is different: it separates a read-only plan job from the build job and cold-starts each worker from a Brief v2 envelope.

## The flow

```
triage → one alignment → escort execution → single final check → smoke + silent archive
```

### 1. Triage

Classify the task with the table in `SKILL.md`: micro-tweak / logic task / UI task / red-line touch. Pick the lightest route that is still honest. A micro-tweak does not get a Spec; a red-line touch gets the full flow even if it is one line.

### 2. One alignment

Do clarification and design in the **same turn** (standalone mode). Do not run a separate planning session or a cold-start build here — that split belongs to router dispatch mode, not standalone mode — and do not send the user a questionnaire.

- **Clarify, at most 2 questions.** Ask only what changes the result: who uses it and in what scene, where the data lives and who owns it, what costs money, which old behavior must not change. If the user cannot answer, write an explicit assumption into the Spec and proceed.
- **Design Gate in the same turn.** For UI tasks, assign L0 / L1 / L2 and freeze the four states before writing code (see `design-gate.md`). Do not ask for a second meeting.
- **Write a one-page Spec shell** to `docs/specs/<YYYY-MM-DD>-<task-slug>.md`, using `templates/spec.md`. The Spec is the plan; never write a second Plan document.

The Spec shell has a status header, goal, scope/non-goals, acceptance checklist, frozen design states (UI), key implementation notes, and a Handoff Notes section. It should fit on one page. If it does not, the task is too big: split it.

### 3. Escort execution

Execute in the same session by default (standalone mode). "Cold start" is a recovery move, not the normal path — its value is a clean context, and the cost is losing the design conversation. Cold-start only when:

- the context is genuinely exhausted and the Spec is complete enough to stand alone, or
- the circuit breaker fired and a fresh session is the handoff.

Before the first edit, run `checkpoint`. If `risk=HIGH`, show `reasons` and wait. During execution, keep checks incremental (one build, one test file) instead of rerunning everything after each edit.

### 4. Single final check

One pass, two layers:

1. **Deterministic:** `verify` on the **added diff lines** (not the whole repository), plus `state-gate` for UI files.
2. **Semantic blind review:** a reviewer with no memory of writing the code, given only the diff against the base, the Spec's acceptance checklist, and the red lines. It may read callers and type definitions (read-only) to catch cross-module regressions. It checks the acceptance checklist item by item and applies the P0 four types from `gatekeeper-rubric.md`.

Any open P0 or any `red` blocks delivery. Fix P0s, then re-check only the delta. Do not start a second full review round for style.

### 5. Smoke, archive, digest

- Give the user the plain-language smoke checklist from `design-gate.md`, not a diff or a log.
- After the smoke pass, move the Spec to `docs/specs/archive/` **silently** (no ceremony, no summary document).
- Reply with a short digest: what changed, acceptance result, any assumption that is still an assumption, and the one next step. Do not paste the Spec.

## Optional worktree entry

Worktrees are **off by default** in Mode A. Turn on a single-step isolation only when:

- `detect.mjs` reports `git.worktree_in_use: true` (the project already uses them), or
- the user explicitly asks to work in parallel.

When on, do exactly one thing: `git worktree add ../<repo>-<task> -b <task>`, then work there. Do not build a scheduler, do not spawn multiple builders, do not reassign tasks between worktrees. Keep at most 2–3 active worktrees; the bottleneck is human review bandwidth. If the host has native worktree support, use it instead of hand-rolling commands.

## Circuit breaker and handoff

If the same error survives three attempts, or the architecture cannot work:

1. Stop editing.
2. Fill the Spec's `## Handoff Notes`: what is done, current branch/worktree and last commit, ruled-out paths and why, the blocking question for the user, and the next session's opening prompt.
3. Set `status: halted`.
4. Tell the user in one sentence why you stopped. Handoff lives in the file, not in chat.
