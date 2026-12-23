# /handoff — Close or hand over cleanly

1. Before merging (`T3` human gate), check whether the base branch
   advanced; if drifted, rebase and re-run `verify` first.
2. State what is done, verified, and merged; what is unfinished and why.
3. List evidence pointers: commits, files changed, verify/state-gate
   results, smoke items for the user to try.
4. Archive the spec/plan per project convention; update decisions doc
   only at merge close-out, and only with user confirmation.
5. Leave the workspace clean: no stray worktrees, no uncommitted
   generated files, next step named in one line.
