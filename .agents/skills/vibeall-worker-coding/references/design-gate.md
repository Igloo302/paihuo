# Design Gate (both modes)

Use for any task that has a user interface. The point is to spend design effort where a wrong guess is expensive, and none where it is not.

## Levels

| Level | When | What ships |
| :--- | :--- | :--- |
| **L0 — no design** | Pure logic, or reusing existing components as-is | No mockup. Code directly. |
| **L1 — code is the prototype** | Motion, micro-interaction, gesture transition, a small layout change | No static mockup: it is slow and lies about motion. Write the interaction logic in the Spec, then tune it live with Preview/hot reload. |
| **L2 — visual gate** | New screen, complex information architecture, multi-form-factor layout | A visual mockup (Figma / reference screenshot / sketch) approved by the user before code. |

Do not over-design. A copy change is L0. Only split a separate design session for 5+ complex screens with an architecture change; otherwise plan and design stay in one turn.

## Four-state freeze

For L1/L2, freeze these into the Spec **before** writing code. Each state needs its behavior and its copy:

| State | Question it answers | Minimum evidence |
| :--- | :--- | :--- |
| **Loading** | What does the user see before data arrives? | Skeleton / spinner / progress, and whether old content stays |
| **Empty** | What does the user see when there is legitimately no data? | Empty copy, illustration or action, never a blank screen |
| **Error** | What does the user see when the request fails? | Error copy, retry path, whether cached data remains |
| **Boundary data** | What happens at the extremes? | Very long text truncates/wraps, 0 / 1 / 10k items, offline, special characters |

The four states are part of acceptance. The reviewer checks them item by item; `state-gate` gives static evidence that the branches exist, not that they are correct. A screen that only handles the happy path is not done.

## Plain-language smoke checklist

Give this to the user at delivery. They can execute every line without reading code:

- Refresh the page — is what you just saved still there? (catches fake persistence)
- Open it in a private/incognito window — does it still work? (catches hardcoded state)
- Go offline, use empty data, or paste a very long string — any blank screen or garbled text? (four states)
- Click two nearby old features — do they still work? (silent regression)
- If this change broke something, can you get back to the previous version? (rollback exists)

## design-system.md

Keep a `docs/design-system.md` under 100 lines: visual tokens, reusable component list, default four-state conventions. Read it at the start of UI work plus one or two approved reference screens. Change it only with a `[DS-Update]` note that states the reason; do not rewrite it silently. A small change to the design system is itself a reviewed change.

## Mode differences

- **Mode A:** VibeAll runs the gate and freezes the states into its one-page Spec.
- **Mode B:** inject the level and the four-state table into the host's plan; do not create a separate design document.
