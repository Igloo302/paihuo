---
status: reviewing
worktree: ../paihuo-fanout
branch: feat/lightweight-fanout
last_sha: d55d9ab
---

# Lightweight Parallel Dispatch (Fan-out / Fan-in)

Issue: https://github.com/Igloo302/paihuo/issues/68

## Goal

Extend the existing `start` and `wait` primitives (both HTTP and MCP) with concurrent batch fan-out, multi-sid fan-in, built-in concurrency capping and 429 slot backpressure, per-branch failure and timeout isolation, and a deterministic minimal multi-branch summary format — with zero new MCP tools, zero new HTTP routes, zero third-party dependencies, and full backward compatibility.

## Scope

- In:
  - `paihuo.py`: `BatchRun`, `exec_start_batch`, `exec_wait_batch`, `exec_wait_sids`, `exec_wait_run_summary`, summary/status helpers, `live_done_event`, ACP `batch_yield`, shutdown cancellation in `stop_all`, updated `MCP_TOOLS` schemas for `start` and `wait`, HTTP `/wait` multi-sid and `summary` parsing.
  - `tests/test_fanout.py`: comprehensive unit and integration tests covering fan-out, fan-in, concurrency cap, 429 backpressure, `batch_yield`, start failure isolation, per-task timeout isolation, wait-window timeout partial results, Island/node isolation, legacy compatibility, bounds/validation, and shutdown safety.
  - `SPEC.md`, `README.md`, `README_zh.md`, `skills/paihuo/SKILL.md`: concise contract docs preserving existing route-table and skill test invariants.
- Out:
  - New MCP tools or HTTP routes.
  - Third-party dependencies, built-in UI, or implicit LLM calls.
  - Changes to single-task `/start`, `/wait?sid=`, or legacy `/wait?run=` (without `summary=true`).
  - Merging to `main` or pushing without user confirmation.

## Acceptance

- [ ] `POST /start` and MCP `start` accept `tasks[]` (mutually exclusive with top-level `target`), enforce `max_concurrent` (1..16, default 4), queue on target `429` slot exhaustion, support ACP `batch_yield` for >4 ACP batch tasks, accept optional `timeout` / `task_timeout` and `wait` (default 120s HTTP / 45s MCP), and auto-generate `run` if omitted.
- [ ] `GET /wait` accepts `?sids=a,b,c` or repeated `?sid=a&sid=b`; MCP `wait` accepts `sids: [...]`. Legacy `GET /wait?run=r` stays byte-for-byte unchanged unless `summary=true` or `r` is a `BatchRun`.
- [ ] Single-branch failures (unknown target, disallowed folder, 502 start failure, non-zero exit, `RESULT: FAIL` even on exit 0, per-task timeout, unknown/ambiguous local `sid`, gone/unreachable remote node, closed/failing Vibe Island) are isolated without aborting or dropping healthy sibling conclusions.
- [ ] Per-task timeout stops only the timed-out branch, marks it `status: "timed_out"` with `result: "FAIL task timeout after Ns"`, releases its concurrency slot, and lets sibling branches complete.
- [ ] Wait-window timeout (`timed_out: true`) returns `200` with conclusions already populated for completed branches.
- [ ] Converged responses carry per-branch `status` (`ok`/`failed`/`timed_out`/`running`/`queued`), `result`, `counts`, and deterministic `summary` capped at 4000 chars.
- [ ] Input validation enforces `target`/`tasks` exclusivity (400), non-empty `tasks` <= 32 (400), `max_concurrent` range (400), unique explicit `id` (400), duplicate explicit `run` (409), conflicting `wait` selectors (400), and active batch cap (429).
- [ ] `stop_all()` cancels queued batch tasks cleanly and wakes blocked `wait(run=...)`.
- [ ] Old behavior kept: exact same 17 MCP tools (with `additionalProperties: false`), exact same 18 routes in `README.md`, `WithoutNodesTest` byte-for-byte equality, `test_mcp.py` 3-arg monkeypatch calls, and `test_skill.py` contract.
- [ ] Full `python3 -m unittest discover -t . -s tests`, `python3 tests/smoke.py`, and `verify.mjs` (zero `red`) pass.

## Implementation notes

- Keep `exec_wait_run(run, timeout_s, hop=False)` completely untouched.
- Separate `AcpClient.batch_yield` from `AcpClient.yields` so `keep_a2a_log` is not triggered.
- Keep `self.lock` discipline strict in `BatchRun`; never call `exec_start`, `exec_stop`, or network/disk waits while holding `BatchRun.lock` or `BATCH_RUNS_LOCK`.
- Poll Vibe Island in `exec_wait_sids` at `WAIT_POLL_SEC` cadence, never `FANOUT_POLL_SEC`.
- Enforce `no second hop` on `NodeError(400, ...)` inside `exec_wait_sids`.

## Assumptions

- `paihuo.py` runs as a single process (`ThreadingHTTPServer`); in-memory `BATCH_RUNS` tracks batch execution state while dispatched sessions are also persisted to `registry.json` with the batch `run` label.
- Branch `summary` is strictly deterministic rule-based text with zero LLM calls.
