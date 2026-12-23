# Mode B — Middleware Hooks

Use this reference only when `detect.mjs` reports `mode: "middleware"`: the project already runs GitHub Spec Kit (`.specify/`), OpenSpec (`openspec/`), or Superpowers. Those tools own the Spec format, the task breakdown, and often the execution and review steps. VibeAll must not compete with them.

## Three principles

1. **No second Spec.** The host's Spec is the Spec. VibeAll adds acceptance criteria and frozen states into it; it never creates a parallel `docs/specs/` document.
2. **No second review round.** The host's review is the review. VibeAll adds the P0 rubric and the anti-fake checklist to it; it does not open its own reviewer after the host has reviewed.
3. **No scheduling takeover.** The host decides what runs when. VibeAll only decides what to inject and what evidence to require. It never spawns builders, assigns tasks, or manages a worktree queue.

Conflict priority: the user's current instruction > project security/data red lines > the host skill's workflow > this VibeAll hook. When they conflict, say so instead of silently choosing.

## The three mount points

| Mount point | When | Inject | Do not |
| :--- | :--- | :--- | :--- |
| **1. Plan injection** | Before the host finalizes its Spec/plan | The triage result, 1–2 critical clarify answers, the acceptance checklist, and the frozen four states for UI tasks | Write a second Spec, reorder the host's tasks, or take over its interview |
| **2. Execution guardrails** | Around code edits | `checkpoint` before editing; `verify` on added diff lines before the host says done; `state-gate` for UI files | Decide the architecture, change the host's branch strategy, or re-run the host's tests on its behalf |
| **3. Review tightening** | When the host reviews, or before merge | The P0 four types and the semantic anti-fake checklist; ask the host's reviewer to check the acceptance items one by one | Open an independent second reviewer, or repeat the full review |

## What VibeAll still owns

- **Triage by semantics** — the host may not distinguish a copy tweak from a red-line touch. VibeAll does.
- **Design Gate** — L0/L1/L2 and the four-state freeze are injected into the host's plan; the host rarely has this.
- **Gate evidence** — the three scripts run at the three moments above; their output is the evidence the host's reviewer should consume.
- **P0 definition and acceptance bar** — see `gatekeeper-rubric.md`.

## Worktrees in Mode B

Yield completely to the host. If the host isolates with a worktree, `checkpoint` records only the worktree path, the branch, and the HEAD — it does not copy files (see the checkpoint downgrade in `blindrun/README.md`). Do not create a second worktree, do not rebase the host's branches, and do not clean up its worktrees.

## Mode B checklist

- [ ] Detected the host tool and named it to the user.
- [ ] Injected acceptance criteria and four states into the host's plan, not a new file.
- [ ] Ran `checkpoint` before edits and `verify` on added diff lines before "done".
- [ ] Gave the host's reviewer the P0 rubric and anti-fake list instead of starting a new review.
- [ ] Left scheduling, branches, and worktrees to the host.
