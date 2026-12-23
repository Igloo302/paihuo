# Root AGENTS.md — VibeAll Routing Block

<!-- Paste at the end of the project's root AGENTS.md. Keep it short: rules and routing only, no procedures. -->

## Priority

Human's current instruction > security and data red lines > subdirectory `AGENTS.md` > this file. On conflict, follow this order and name the conflict.

## Routing

- Detect the mode: `node scripts/detect.mjs` → `standalone` or `middleware`.
- Triage by semantics, not file count:
  - micro-tweak (copy/color/spacing, no behavior) → fast pass, no Spec;
  - logic task → one-page Spec, one clarify turn, execute;
  - UI task → Design Gate + freeze Loading / Empty / Error / boundary first;
  - red-line touch (auth, payments, DB schema/migration, CI/deploy, env vars, external contract) → full flow even for one line.
- Diff size is a post-hoc check: if a fast pass crosses ~3 files or a red-line path, stop and upgrade.

## Red lines

- Snapshot before editing (`checkpoint`); `risk=HIGH` → show reasons and wait for confirmation.
- Same error three times without a fix → stop and write Handoff Notes.
- Before "done": `verify` on added diff lines + independent review against the P0 four types.
- Build green is not acceptance. Acceptance = verify red-free + P0 zero + four states (UI) + human smoke.

## Scripts

Zero-dependency Node 20+, JSON stdout, stderr summary, exit `0/1/2`.

- `node scripts/checkpoint.mjs --files <csv> [--command "<cmd>"]`
- `node scripts/verify.mjs` (default: added diff lines)
- `node scripts/state-gate.mjs --files <UI files>`
- `node scripts/detect.mjs`

Never fake a script result. A quiet skip means "not checked", not "passed".

## Docs

- `docs/specs/` active Specs; `docs/specs/archive/` is not searched by default.
- `docs/architecture.md`, `docs/design-system.md`, `docs/decisions.md`: living docs, changed with a stated reason.
