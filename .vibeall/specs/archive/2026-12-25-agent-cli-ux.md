---
status: building
branch: main
---

# Agent-Friendly CLI Experience (Unified `--json`, Exit Codes, `scan`/`doctor`, `mcp-config`)

## Goal

Make every `paihuo_cli.py` subcommand uniformly support `--json` (and `PAIHUO_JSON=1`) with explicit exit codes (`0` OK, `1` operational/check error, `2` usage/invalid args, `130` cancelled), add machine-wide target scanning via `paihuo scan` and `paihuo doctor` (reporting `ready` / `needs_login` / `not_installed` / `not_running` / `needs_config` / `disabled` / `error` with fix hints and zero secret leakage), and add `paihuo mcp-config` to output ready-to-use MCP configuration snippets for Claude Code, Cursor, and generic Streamable HTTP clients.

## Scope

- In:
  - `paihuo_cli.py`: `EXIT_OK`/`EXIT_ERROR`/`EXIT_USAGE`/`EXIT_CANCELLED` constants, `CliError(..., exit_code=...)`, `emit_json()` defaulting `exit_code`, `--json` parity for `check-plugin` and `serve`, read-only zero-secret `scan_all_targets()`, `paihuo scan` subcommand with `--tier`/`--status` filters, enhanced `paihuo doctor` including target scan section and JSON fields, `paihuo mcp-config` supporting `claude-code` (`claude`), `cursor`, `generic` (`http`), and `all` with human default token output / `--mask` and `--json` default placeholder / `--include-token` (`--raw`), updated `HELP_TEXT`.
  - Docs: `AGENTS.md`, `README.md`, `README_zh.md`, `CLAUDE.md`, `llms.txt` (preserving all tested tables/blocks and `AGENTS.md` non-degradation rules).
  - Tests: `tests/test_cli_agent_ux.py`.
- Out:
  - Modifying `api-key.txt`, stopping any running user service, or changing `install.sh` exit codes.
  - Invoking macOS `security` Keychain commands or printing secret credential file contents in `scan` / `doctor` / default `mcp-config --json`.
  - Breaking existing `tests/test_installer.py`, `tests/test_examples.py`, `tests/test_skill.py`, or `tests/test_mcp_routes.py` contracts.

## Acceptance

- [ ] Every subcommand (`setup`, `init`, `start`, `stop`, `restart`, `status`, `doctor`, `scan`, `mcp-config`, `logs`, `key`, `uninstall`, `check-plugin`, `serve`, `help`) supports `--json` / `PAIHUO_JSON=1` and emits a single valid JSON object with `ok`, `command`, and `exit_code`.
- [ ] Exit codes are explicit and consistent: `0` OK, `1` operational/check error (including port conflicts, `key_missing`, failed `check-plugin`/`serve`), `2` usage/argument error (`invalid_args`, `invalid_port`, `invalid_label`, unknown flag, conflicting flags), `130` `KeyboardInterrupt`.
- [ ] `scan_all_targets()`, `paihuo scan`, and `paihuo doctor` inspect Standard and Experimental targets without reading or leaking secrets and classify status (`ready`, `needs_login`, `not_installed`, `not_running`, `needs_config`, `disabled`, `error`) with actionable fix hints.
- [ ] `paihuo scan` supports `--tier` and `--status` filtering and runs fast even when the service is stopped.
- [ ] `paihuo doctor` preserves all existing checks/strings (including `examples_error` safety and `[X]` scoping) while adding `目标状态扫描：` in human output and `scanned_targets`/`scan_summary` in JSON output.
- [ ] `paihuo mcp-config` outputs snippets for `claude-code` (`claude`), `cursor`, `generic` (`http`), and `all`; human mode embeds the real Bearer token by default (with stderr warning) unless `--mask` is passed; `--json` mode uses `<PAIHUO_API_KEY>` placeholder by default (`token_included: false`) unless `--include-token`/`--raw` is passed; `--mask` + `--include-token`/`--raw` exits `2`.
- [ ] Docs (`AGENTS.md`, `README.md`, `README_zh.md`, `CLAUDE.md`, `llms.txt`) accurately document `scan`, `mcp-config`, `--json` parity, and exit codes.
- [ ] Full test suite, `tests/test_cli_agent_ux.py`, `tests/test_adapter_tiers.py`, `tests/smoke.py`, `verify.mjs` (zero genuine `red` on new lines), and isolated blind review (zero open P0) pass.

## Handoff Notes

Implementation in progress on `main` alongside adapter stability tiering changes.
