---
status: building
branch: main
---

# Adapter Stability Tiering & Experimental Target Isolation

## Goal

Explicitly distinguish Standard adapters (`island`, `acp`, `cli`, `a2a`, `plugin`) from Experimental adapters (`grokbot:desktop`, `gemini:web`, `doubao:desktop`) in code configuration and `/targets` (HTTP, MCP, and CLI) output, and guarantee that a failing, crashing, or hanging experimental target is strictly isolated and never disrupts `paihuo` startup, `/health`, or `/targets`.

## Scope

- In:
  - `paihuo.py`: Declarative `STANDARD_ADAPTERS` / `EXPERIMENTAL_ADAPTERS` registry, `PAIHUO_EXPERIMENTAL` env control (non-fatal warning on unknown tokens), hardened `_load_bridge_module`, bounded parallel timeout probing with deduplicated fault logging, `tier` field on all `/targets` rows (standard local rows ordered before experimental local rows), inline `"experimental"` fault map on `/targets` (only when actual faults occur), peer node `tier` preservation/inference, runtime `run_*_job` (`SystemExit` / empty exception / malformed `files`) and `*_send` hardening, `/health` single-pass probing without leaking error details, MCP `targets` description update.
  - `gemini_web.py`: Harden `_load_image_helper` to catch `(Exception, SystemExit)`.
  - `paihuo_cli.py`: `extract_targets_by_tier`, `extract_experimental_errors`, distinct experimental labels in `_format_target_summary`, `targets_by_tier` and optional `experimental` in `status` / `doctor` JSON output and non-fatal warnings in human output.
  - `SPEC.md`, `README.md`, `README_zh.md`: Minimal docs matching the wire contract (preserving existing tested blocks and table formats).
  - Tests: Update `tests/harness.py`, `tests/test_a2a_client.py`, `tests/test_plugins.py`, `tests/test_nodes_errors.py`, `tests/test_installer.py`; add `tests/test_adapter_tiers.py`.
- Out:
  - Modifying `api-key.txt`, `llms.txt`, or any active service.
  - Changing `/health` top-level schema or adding error details to unauthenticated `/health`.
  - Breaking existing `grokbot_desktop`, `gemini_web`, `doubao_desktop` module globals or `*_target_rows()` functions.

## Acceptance

- [ ] Code defines declarative `STANDARD_ADAPTERS` and `EXPERIMENTAL_ADAPTERS` registries with `adapter_tier()` and `target_tier_for_id()` helpers.
- [ ] Every target row in HTTP `/targets` and MCP `targets` includes `"tier": "standard"` or `"tier": "experimental"`; local standard targets always appear before local experimental targets; peer nodes preserve valid `tier` or infer it when omitted.
- [ ] `PAIHUO_EXPERIMENTAL` supports disabling all (`0`/`false`/`no`/`off`/`none`), enabling all (unset/blank/`1`/`true`/`yes`/`on`/`all`), or comma-separated subset selection; unknown tokens warn once to stderr without exiting.
- [ ] Broken/crashing experimental bridge files (syntax error, import error, `RuntimeError`, `SystemExit`, directory, broken symlink) never prevent `paihuo.py` from starting, never pollute `/health` schema or leak tracebacks, report `"experimental": {<kind>: "load failed: ..."}` in `/targets`, and return `503` only for `/start` on that bridge.
- [ ] Crashing or hanging `missing()` probes are isolated with bounded parallel timeout (`EXPERIMENTAL_PROBE_TIMEOUT_SEC = 1.0`), reuse in-flight probes without spawning duplicate threads, emit `"experimental": {<kind>: "probe failed: ..." | "probe timed out after ..."}` only on real faults (never when absent/missing/disabled), and recover cleanly once fixed.
- [ ] Runtime `run_*_job` catches `(Exception, SystemExit)`, guards `gemini_web` `files` type, uses non-empty failure reasons, and always releases live slots and signals `done`.
- [ ] `paihuo_cli.py` exposes `targets_by_tier`, labels experimental targets distinctly in summary output, and treats experimental faults as non-fatal warnings in `status` / `doctor`.
- [ ] Existing tests, `tests/test_adapter_tiers.py`, `tests/smoke.py`, `verify.mjs` (zero `red`), and isolated blind review (zero open P0) pass.

## Handoff Notes

Implementation in progress on `main` (HEAD `e74e1a9`).
