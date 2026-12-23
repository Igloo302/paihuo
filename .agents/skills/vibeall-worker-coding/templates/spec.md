---
status: planning        # planning | building | reviewing | halted
worktree:               # path or branch, optional
last_sha:               # optional
---

# <Task name>

## Goal

<One paragraph: why this exists and what the user gets.>

## Scope

- In: <what this change includes>
- Out: <explicitly excluded, to stop scope creep>

## Acceptance

- [ ] <a check the reviewer can verify item by item>
- [ ] <another check>
- [ ] Old behavior kept: <the behavior that must not change>

## Design freeze (UI only; delete for L0)

- Level: L1 / L2
- Mockup: <link / node id / screenshot path>
- Loading: <behavior and copy>
- Empty: <behavior and copy>
- Error: <behavior and copy>
- Boundary: <long text / extreme values / offline>

## Implementation notes

<Modules, data model or interface changes, key constraints. This Spec is the plan; do not write a second one.>

## Assumptions

<Answers the user could not give, written as explicit assumptions. Execution must not silently change them.>

## Handoff Notes

<Only when halted: progress, ruled-out paths, blocker, and the next session's opening prompt.>
