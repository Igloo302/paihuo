---
status: building
branch: feat/agent-install-ux
last_sha: 7947fe8
---

# Agent-Friendly CLI Install Experience (Follow-up to #45 / PR #47)

## Goal

Make installing and checking `paihuo` via CLI smooth, non-interactive, deterministic, and concise for AI Agents as well as humans, with structured single-line JSON output (`--json` / `PAIHUO_JSON`), stable error codes, pre-flight port safety before side effects, automatic fallback when OS service registration is unavailable, and minimal Agent entry docs (`AGENTS.md`, `README.md`, `skills/paihuo/SKILL.md`).

## Scope

- In:
  - `install.sh`: `--json` / `PAIHUO_JSON`, pure-bash `json_escape` + `die_code`, `--ref` archive URL supporting branches/tags/SHAs, copy `AGENTS.md` if present, non-interactive `</dev/null` redirection.
  - `paihuo_cli.py`: structured `CliError(code, extra)`, `--json` / `PAIHUO_JSON` and `--verbose` on top-level and subcommands, `extract_target_ids`, pre-flight port check before wrapper/rc/stop side effects, automatic fallback on `service_register_failed` (not `service_conflict`), ASCII digit/label hardening, bounded reads, `stdin=DEVNULL`, `cmd_key --raw --json` refusal, crisp human output.
  - `AGENTS.md`: concise non-interactive Agent install guide (must NOT contain words that degrade `verify.mjs`).
  - `README.md`: concise `### 给 AI Agent / For AI Agents` subsection.
  - `skills/paihuo/SKILL.md`: prose-only note in `## 准备` (keep all bash blocks and 7-row error table intact).
  - `tests/test_installer.py`: tests for JSON mode, error codes, pre-flight preservation, service-register fallback, validation hardening, and `AGENTS.md` non-degradation.
- Out:
  - Modifying `paihuo.py`.
  - Touching port `8977` or `~/Library/LaunchAgents/com.<user>.paihuo.plist`.

## Acceptance

- [ ] `install.sh --json` (and `PAIHUO_JSON=1`) emits strictly one valid JSON object on stdout on both success and failure (no human banner/warnings polluting stdout), supports `--ref` for branches/tags/SHAs, copies `AGENTS.md`, and redirects stdin on probes/curl.
- [ ] `paihuo_cli.py` supports `--json` / `PAIHUO_JSON` and `--verbose` both before and after subcommands, emits stable `code` strings on all `CliError` paths, extracts `target_ids`, never leaks raw `api-key.txt` in JSON output (and rejects `key --raw --json`).
- [ ] Pre-flight port check runs before wrapper/rc/config edits in `cmd_setup` (when not already owned & running) and before stopping an existing running service when switching ports in `cmd_setup` / `cmd_restart`.
- [ ] `service_register_failed` in `launchd`/`systemd` automatically falls back to `background` with `fallback_note`, while `service_conflict` and post-registration health failures still fail cleanly without masking errors.
- [ ] Hardening: ASCII-only digits in `validate_port`/`read_pid_file`, reject leading `-` in `validate_label`, bounded `http_get_json` (1 MiB, catches `UnicodeEncodeError`), deadline-capped `/health` timeout, bounded tail read in `read_tail_lines`, `stdin=DEVNULL` on helper subprocesses.
- [ ] `AGENTS.md` guides Agents concisely without triggering `verify.mjs` degradation; `README.md` and `skills/paihuo/SKILL.md` preserve all existing test contracts.
- [ ] Old behavior kept: `paihuo.py` untouched; `smoke.py`, `test_examples`, `test_skill`, `test_plugin_check`, `test_mcp_routes`, and `test_installer` (Python 3.12 and 3.9.6) pass.
