# /plan — Plan before building

Read-only planning step. Do not edit source files in this step.

1. Read the relevant code and project docs (architecture, decisions,
   design system if present). Protect the main context: delegate wide
   searches to a read-only subagent when the host supports it.
2. Produce a plan the user can approve in one read:
   - Approach in 3-5 bullets
   - File boundary: exact files to touch, and files explicitly untouched
   - 1-3 smoke items in plain language (how the user verifies)
   - Risks and open questions, at most 2 rounds of questions total
3. For UI work, freeze Loading / Empty / Error / boundary states.
4. Stop and wait for approval. No approval, no build. If `build` or
   `/review` later uncovers a plan/Spec defect, return here to revise
   instead of patching around it in `build`.

If a mature spec skill owns planning (middleware mode), inject the
acceptance checklist and frozen states into its plan instead of
writing a second Spec.
