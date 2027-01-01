# CLAUDE.md

This file provides repository guidance for Claude Code and other coding agents working on `paihuo`.

## Positioning & Architecture Principles

- `paihuo` is a **pure-CLI, headless, agent-friendly** local multi-agent dispatch router and minimal protocol layer.
- Default output is **conclusion-only (`RESULT:`)** to protect the caller's context window.
- **Zero third-party runtime dependencies** (Python 3.9+ stdlib only). Do not introduce frontend build chains, built-in UIs, or implicit LLM calls inside the kernel.
- Keep target adapters clearly separated:
  - **Stable / Standard:** `cli:`, `acp:`, `a2a:`, `<plugin>:`, `<node>/`, Island bridge.
  - **Experimental:** the plugins in `experimental/` (`grokbot`, `gemini`, `doubao`: loopback CDP only; `muse`: Node, a pairing with Muse's service), which are not installed by default.

## Key Files

- `paihuo.py`: Core HTTP server (`127.0.0.1:8977`), MCP Streamable HTTP endpoint (`/mcp`), A2A server/client, ACP/CLI/plugin/node dispatch.
- `paihuo_cli.py`: CLI installer & service manager (`setup`, `init`, `start`, `stop`, `restart`, `status`, `doctor`, `scan`, `mcp-config`, `logs`, `key`, `uninstall`, `check-plugin`, `serve`). It also decides which server is started, `paihuo.py` or the one of `ts/`. All subcommands support `--json` / `PAIHUO_JSON=1` with exit codes `0` / `1` / `2` / `130`.
- `paihuo_tasks.py`: The CLI commands that hand out work (`targets`, `run`, `wait`, `show`, `send`, `sessions`, `cancel`), a client of the HTTP routes. `paihuo_cli.py` loads it only for them. They also exit with `3` (service out of reach) and `4` (no conclusion yet).
- `paihuo_switch.py`: `paihuo server`, which switches to the new server on trial (`ts/`) and back. `paihuo_cli.py` loads it only for that.
- `install.sh`: Non-interactive installer (supports `--json` / `PAIHUO_JSON=1`).
- `SPEC.md`: Language-agnostic wire protocol contract.
- `AGENTS.md`: Non-interactive install & health-check guide for AI agents.
- `llms.txt`: Minimal agent discovery index.
- `docs/plugins.md`: Out-of-process adapter/plugin specification (ACP v1 subset).
- `skills/paihuo/SKILL.md`: Dispatch workflow skill for non-MCP agents.

## Common Commands

```bash
# Run full unit test suite (stdlib only, no real agents launched)
python3 -m unittest discover -t . -s tests

# Run targeted doc/contract tests
python3 -m unittest tests/test_skill.py tests/test_examples.py

# Run end-to-end smoke test (spawns two local paihuo instances with mock_acp)
python3 tests/smoke.py

# Check a plugin manifest and one turn
python3 paihuo.py --check-plugin examples/plugin-echo --prompt "hello"
```

## Guardrails

- **Never read, print, or commit raw secrets** (`api-key.txt`, `paihuo key --raw`, `token_file` contents).
- **Loopback only:** Bind to `127.0.0.1` only; never bind `0.0.0.0` or add Funnel/public exposure defaults.
- **No unrequested destructive actions:** Do not run `uninstall --purge` or delete active data directories.
- **Facts match code:** When updating docs (`README.md`, `README_zh.md`, `SPEC.md`, `AGENTS.md`, `llms.txt`, `SKILL.md`), verify CLI flags, routes, and MCP tool definitions against `paihuo.py` and `paihuo_cli.py`.
- Keep changes minimal and avoid modifying unrelated files.
