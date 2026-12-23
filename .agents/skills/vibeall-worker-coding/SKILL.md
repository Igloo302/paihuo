---
name: vibeall-worker-coding
description: Use when the user asks to build, fix, or change code in this project and the change is more than a one-line tweak. Plan first, blind review, verify, merge gate.
---

# VibeAll — Vibe Coding Router

**Core idea: the session is RAM, the filesystem is disk.** Chat history does not count; only files on disk count. VibeAll routes; it does not reinvent execution. When a mature skill or tool already does a job, call it. When none exists, the loaded reference gives a fallback that is enough on its own.

## 1. Detect the mode first

Run the read-only detector before choosing any flow:

```bash
node scripts/detect.mjs
```

It prints JSON: `mode` (`standalone` | `middleware`), `coverage` (`.specify` / `openspec` / Superpowers), `stack`, `git`, `worktree_in_use`.

- `standalone` → **Mode A**: VibeAll owns the whole flow. Load `references/standalone-flow.md`.
- `middleware` → **Mode B**: a mature spec/execution skill owns planning. VibeAll mounts at three hooks. Load `references/middleware-hooks.md`.
- Without `.vibeall/` installed, infer from the project: `.specify/`, `openspec/`, or Superpowers markers mean middleware; otherwise standalone.

`references/design-gate.md` and `references/gatekeeper-rubric.md` apply to both modes.

## Work units & gates

- `plan` (`/plan`, `T1`) -> `build` (worktree edit, `T2`) -> `review`
  (`/review`, isolated heterogeneous blind review seeing spec + diff
  only, `T1`) -> `merge` (`/handoff` close-out & confirmation, `T3`).
- `detect`, `checkpoint`, `verify`, and `state-gate` are **automatic
  script gates**, not LLM work units. Keep `verify` (script gate)
  distinct from `merge` (`T3` human-confirmed unit).
- **Four loop rules:**
  1. `build <-> review` rework cap is **2 attempts**; exceeding closes
     `stopped:escalated`.
  2. If `build` or `review` uncovers a defect in the plan/Spec itself,
     explicitly return to `/plan` to revise instead of patching in `build`.
  3. Before merging, check whether the base branch advanced; if drifted,
     rebase and re-run `verify` before merging.
  4. **Fast lane:** 1–2 obvious typos or single-line small edits skip
     full `plan -> review` (Router handles directly or `build -> verify -> merge`).

## 2. Triage by semantics, not file count

Do not open a Spec because a diff touched three files. Classify the task first:

| Task shape | Signals | Route |
| :--- | :--- | :--- |
| **Micro-tweak** | Copy, color, spacing, font size, one obvious edit, no behavior change | Fast pass: no Spec, snapshot, edit, verify added diff lines, report |
| **Logic task** | Behavior, data flow, API, state, or a bug fix with unclear scope | Simplified alignment: one-page Spec shell, one clarify turn, execute |
| **UI task** | New screen, major layout, new interaction, multi-state surface | Four-state freeze: Design Gate L1/L2, freeze Loading / Empty / Error / boundary before coding |
| **Red-line touch** | Auth, payments, DB schema/migration, CI/deploy, env vars, external contract | Full flow even for one line, regardless of shape |

**Diff stats are post-hoc verification, not the gate.** After a fast pass, count the diff: if it exceeds ~3 files or touches a red-line path, stop and upgrade to a simplified alignment. Never let "it looked small" excuse an unplanned change.

Not every task deserves the flow. Skip it entirely for unvalidated 0→1 prototypes, throwaway scripts, micro tools (<3000 lines or <1 month), and high-sensory tuning (gesture feel, shaders, animation curves) that needs a second-level edit-look-adjust loop.

## 3. Four red lines (both modes)

1. **Snapshot before change; pause on high risk.** Run `checkpoint` before touching source. `risk=HIGH` → post `reasons` verbatim and wait for confirmation. Never decide on the user's behalf that an `rm -rf` or a migration is fine.
2. **Circuit breaker.** After 2 failed `build <-> review` rework
   rounds (or the same error failing repeatedly), stop and close
   `stopped:escalated`. Write progress, ruled-out paths, and blockers
   into the Spec's Handoff Notes; hand off. Do not burn budget looping.
3. **Delivery gate: verify diff lines + P0 four types.** Before saying "done / ready / committed", run `verify` on the newly added lines and a blind review against the P0 rubric. Any `red` or any open P0 blocks delivery.
4. **Build green is not acceptance.** A passing `typecheck`/`build` proves compilation, not that the feature works. Acceptance also needs the Spec checklist, four states (UI), and a human smoke pass. Never present "all checks green" as "the task is done".

## 4. Script contract

Paths are relative to the project root. Zero-dependency Node 20+. JSON on stdout, human summary on stderr, exit `0=pass / 1=problem / 2=script error`.

| Moment | Command | Read |
| :--- | :--- | :--- |
| Before any edit | `node scripts/checkpoint.mjs --files <csv> [--command "<cmd>"]` | `risk`, `reasons`, snapshot or ref id |
| Before delivery | `node scripts/verify.mjs` (default: added diff lines) | `red` blocks; judge each `yellow` |
| UI change, before delivery | `node scripts/state-gate.mjs --files <UI files>` | `missing` states; a quiet skip means nothing was checked |
| Mode choice | `node scripts/detect.mjs` | `mode`, `coverage`, `stack` |

This edition ships all four scripts under `scripts/`; they are the
deterministic anchor and run from the installed skill folder.

The scripts supply evidence, not conclusions. The agent judges each hit and says why. Exit `2` is a script error: paste stderr, use the manual equivalent, and never pretend the check ran. If a script cannot run (Node < 20, missing file), say so and fall back to a manual checklist.

## 5. Load on demand

| Need | Read |
| :--- | :--- |
| Mode A full flow, Spec shell, blind review, optional worktree | `references/standalone-flow.md` |
| Mode B three mount points and the three principles | `references/middleware-hooks.md` |
| Design levels, four-state freeze, plain-language smoke list | `references/design-gate.md` |
| P0 definition, anti-fake checklist, acceptance bar | `references/gatekeeper-rubric.md` |
| Spec shell and root AGENTS routing block | `templates/` |

Mode B in one line: inject acceptance criteria into the host's planning, guard its execution with the scripts, tighten its review with the P0 rubric. Produce no second Spec, run no second review round, steal no scheduling.

Version 0.2.0.

Slash commands ship with this skill and install into the project
`.agents/commands/`: `/plan` (read-only plan, approval gate),
`/review` (independent blind review), `/handoff` (clean close-out).
They are thin entry points into the steps above, not copies of them.

## Pipeline shape in standalone mode (no router)

Mode qualifier: this summary applies to **standalone mode** — planning
and build stay in the **same session**, and cold start is a recovery
move (context exhaustion or circuit breaker), not the normal path. In
router dispatch mode the router separates plan and build into distinct
cold-start jobs; that split is not a standalone requirement.

Pick the rung your host supports and say which (`L0 / L1 / L2` is
reserved for design fidelity):
- **Rung 2** — supervised cross-model subagents: the plan session
  dispatches build and blind review; parent decides at checkpoints
  only; blind review gets spec + diff only, never parent reasoning.
- **Rung 1** — one model, phase-separated handoffs (default): context
  resets between phases; handoff is files (spec on disk, diff for
  review), so blindness comes from context isolation.
- **Rung 0** — single session: simulate isolation with files (spec on
  disk, reset/compact, review reads spec + diff only); honest label:
  no true blind review at this rung.

Selection: prefer Rung 2 for high-risk modules when available, Rung 1
for routine work. Never silently downgrade — report the rung and its
quality cost. Invariants at every rung: spec before build, review
isolation, compressed callback, close-out, `T3` merge gate.
