# CONTRIBUTING_AGENT.md — Plugin adapter boundaries for coding agents

This guide is for **AI coding agents** that implement or change **paihuo plugins** (out-of-process target adapters). Plugins speak the **ACP v1 subset** defined in [docs/plugins.md](docs/plugins.md). There is no separate plugin protocol—extend the existing model only.

## Stay in the adapter layer

- Change files inside the **plugin folder** (`plugin.json`, your program, optional README for users).
- **Do not modify** `paihuo.py`, `paihuo_cli.py`, `paihuo_tasks.py`, or `paihuo_switch.py` to register a new target.
- **Do not reimplement** paihuo routing, hop forwarding, registry layout, or permission auto-answers inside the plugin.

## Security and credentials

- **Never read, print, paste, or commit** paihuo’s secrets (`~/.paihuo/api-key.txt`, `paihuo key --raw`) or **other applications’** credential files.
- Your plugin **may** read secrets from **its own** documented store (for example `~/.config/<your-plugin>/token` with mode `0600`), but must not log or echo them on stdout.
- stdout is **JSON-RPC only**; diagnostic text belongs on **stderr** (paihuo stores it in `logs/<sid>.stderr.log`).
- Adapters that open sockets must default to **loopback** (`127.0.0.1`). Do not bind listener services to `0.0.0.0` as part of a plugin.

## Behaviour agents must preserve

- **No implicit LLM usage** in the adapter unless the plugin’s documented job is to call a model; the paihuo kernel does not call models on your behalf.
- **Conclusion for callers**: prefer a standalone line `RESULT: …` (success) or `RESULT: FAIL …` (failure) so `/wait`, MCP, and CLI tasks return `found: true`. **Omitting `RESULT:` is not a protocol failure**; callers then use the full turn text and `found: false` (see docs/plugins.md).
- **Permissions**: before writes, outbound messages, or spend, send `session/request_permission` and wait for the answer. Honor `_meta.paihuo.permission` on **`session/new` and `session/resume`** (`work` vs `readonly`). On `session/prompt`, `_meta.paihuo` is present only when the user changed an `accepts_on_send` field mid-conversation (for example `model`), not on every turn. With `readonly`, paihuo selects a `reject_once` / `reject_always` option, not `allow_*`.

## Wire contract (same as docs/plugins.md)

| Step | Requirement |
| --- | --- |
| Transport | One JSON object per line on stdin/stdout, UTF-8, flushed immediately |
| `initialize` | Respond with `{"protocolVersion": 1}` |
| `session/new` | Respond with a `sessionId`; read `_meta.paihuo` for `target`, `permission`, optional `model` / `effort` / `files` |
| `session/resume` | Same `_meta.paihuo` shape as `session/new`, including `permission` |
| `session/prompt` | Accept `prompt` text chunks; stream replies via `session/update` (`agent_message_chunk`); end with `stopReason` (usually `end_turn`). Optional `_meta.paihuo` only when `accepts_on_send` changed |
| Errors | Unusable session: error on `session/new` (e.g. code `-32000`). Turn errors: JSON-RPC `error` on `session/prompt` |
| Cancel | On `session/cancel`, stop work and answer the pending `session/prompt` with `{"stopReason": "cancelled"}` |
| Silence / timeout | Follow docs/plugins.md for 120s silence, turn time limits, and SIGTERM after cancel |

## Validate locally

```bash
cp -R examples/plugin-echo ~/my-plugin
python3 paihuo.py --check-plugin ~/my-plugin --prompt "hello"
python3 -m unittest tests.test_plugin_contract tests.test_plugin_check tests.test_examples -v
```

`--check-plugin` uses `permission: readonly` and does not exercise cancel or `work` permissions; after enabling the plugin, test `/send`, `/stop`, and real permission prompts with `"permission": "work"` in `plugins.json`.

## CI contract suite

`tests/test_plugin_contract.py` checks manifest rules, `RESULT:` extraction, permission picking, and a smoke path through `examples/plugin-echo` using stubs only (no real agents). It is included in `python3 -m unittest discover -t . -s tests`.