# Gatekeeper Rubric (both modes)

The gate exists to stop machine-invisible problems. Run deterministic checks first, then spend model tokens on semantics only.

## Division of labor

| Layer | Owner | Checks |
| :--- | :--- | :--- |
| Regex / static scan | `verify.mjs` | Secrets, hardcoded tokens, empty catch, TODO/FIXME/mock, dead local imports, undefined `process.env` |
| Static UI keyword scan | `state-gate.mjs` | Whether Loading / Empty / Error / truncation branches exist (Web, SwiftUI, Compose, Flutter) |
| Semantic judgment | The reviewer (LLM) | Whether the branch is correct, whether data is real, whether acceptance items are actually met, whether old behavior broke |

Never re-implement a regex in your head, and never ask a regex to judge semantics. `verify` supplies file/line/message evidence; the reviewer decides what it means. A clean script run is not a review, and a semantic review does not replace the scripts.

## P0 — exactly four types

Only these trigger a fix loop:

1. **Violates the Spec's core acceptance criteria, or misses a four state** (Loading / Empty / Error / boundary).
2. **Security, permission, or data-corruption problem.**
3. **A definite crash, race condition, or infinite loop.**
4. **Breaks a public interface contract, or bypasses/deletes tests to force a pass.**

Everything else is P1 or a nit: record it, do not loop on it. When reporting, paste the P0/P1 list verbatim; do not summarize it into "minor issues".

## Semantic anti-fake checklist

A screen that looks right is not proof. Check each one against the diff and, where needed, the running app:

- **Fake data:** hardcoded rows, `localStorage`/in-memory state pretending to be backend persistence, a button with a hardcoded delay simulating loading.
- **Swallowed errors:** empty catch, "saved successfully" on failure, an error state disguised as an empty state.
- **Secrets in the client:** plaintext keys/tokens in frontend code or committed config; a database with access control off.
- **Silent regression:** a new feature breaks an old one; only the new path was tested.
- **Billing loop:** render/retry logic that hammers a paid API.
- **Missing four states:** happy path only; blank or garbled output for Loading/Empty/Error/boundary.

Each hit maps to a P0 type above (usually 1 or 2). Write the evidence location; do not write "the code looks fragile".

## Acceptance bar

Delivery requires all of:

- `verify` has no `red` on the added diff lines;
- `state-gate` reports no missing states for UI changes (a quiet skip means no UI change was present, not a pass);
- the blind review has zero open P0 and has walked the acceptance checklist item by item;
- the user has done the plain-language smoke pass, or explicitly waived it.

`typecheck` / `build` green is necessary at most, never sufficient. Never report "all checks green" as "the task is done".

## Blind review input discipline

- The first review uses a fresh read-only reviewer with no memory of writing the code.
- Give it only the diff against the base, the Spec's acceptance checklist, and the red lines. Do not pass the planning or coding chat.
- It may read callers of changed functions and core type definitions, read-only, to catch cross-module breakage. It may not edit.
- After P0 fixes, re-check the delta with the same reviewer to reuse context. Start a new reviewer only if the approach changed materially.
