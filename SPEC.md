# paihuo Wire Protocol Specification (`SPEC.md`)

**Version:** `0.1.0` (derived from the current `paihuo.py` reference implementation)  
**Status:** Draft — language-agnostic wire contract for routers, clients, and adapters.

This document specifies the minimal, deterministic wire contract of `paihuo`: a pure-CLI, headless, agent-friendly local multi-agent dispatch router. Any implementation in any language that conforms to this spec can interoperate with `paihuo` clients, MCP hosts, peer routers, and plugin adapters.

---

## 1. Transport, Addressing & Auth

- **Default bind:** `127.0.0.1:8977` (loopback only; configurable via `PAIHUO_PORT`, `1..65535`). Cross-machine exposure is delegated to an encrypted tunnel (e.g. Tailscale Serve HTTPS or SSH local forwarding), never `0.0.0.0`.
- **Auth:** `Authorization: Bearer <api-key>` on every route **except**:
  - `GET /health`
  - `GET /a2a/<target>/.well-known/agent-card.json` (A2A Agent Cards)
- **Content type:** `application/json` (UTF-8).
- **MCP endpoint:** `POST /mcp` (also `/mcp/`) speaking Streamable HTTP JSON-RPC 2.0.
  - Supported `MCP-Protocol-Version` values: `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05` (omitted header accepted; `initialize` responds with `2025-11-25`).
  - `GET /mcp` returns `405` (`Allow: POST, DELETE`); `DELETE /mcp` returns `204`.
  - When an `Origin` header is present, only `http(s)://localhost|127.0.0.1|[::1]` (any port) or `https://<same-Host>` is accepted; all others return `403`.
  - Max request body: `1 MB` (chunked transfer supported).
- **Determinism:** The kernel performs only deterministic routing, process/protocol supervision, and rule-based result extraction. It has no built-in UI and makes no implicit LLM calls.

---

## 2. Core Primitives

The minimal dispatch loop uses four primitives, exposed over both HTTP and MCP (`POST /mcp`):

| Primitive | HTTP Route | MCP Tool | Read-only | Purpose |
| --- | --- | --- | --- | --- |
| `targets` | `GET /targets` | `targets` | Yes | Discover routable target IDs and adapter availability |
| `start` | `POST /start` | `start` | No | Dispatch a task to a target; returns `sid` immediately |
| `wait` | `GET /wait?sid=...` or `?run=...` | `wait` | Yes | Block until turn completion, attention required, or timeout |
| `show` | `GET /show?sid=...` | `show` | Yes | Fetch the conclusion line (`extract=result`) or paged output |

For 1:1 parity with HTTP routes, the MCP server exposes 13 additional management/bridge tools (17 total): `send`, `stop`, `archive`, `resume`, `restart`, `sessions`, `pending`, `usage`, `earlier`, `find`, `tasks`, `inbox`, `health`.

### 2.1 `targets`

Returns available targets (local standard targets first, then local experimental targets, then configured peer nodes if any). Every target row includes `"tier": "standard"` or `"tier": "experimental"` (for peer nodes, a valid `tier` returned by the peer is preserved; otherwise it is inferred from the target ID).

Must not fail the whole call solely because an optional bridge (such as Vibe Island) is missing or closed, or because an experimental adapter fails to load, crashes, or hangs during probing. Experimental adapters can be toggled via `PAIHUO_EXPERIMENTAL` (unset/`1`/`true`/`all` enables all; `0`/`false`/`no`/`off`/`none` disables all; comma-separated adapter kinds such as `gemini` enable a subset; unknown tokens emit a one-time warning to `stderr`). When an experimental adapter encounters an actual fault (`load failed`, `probe failed`, or `probe timed out`), the response includes an inline `"experimental"` map (`{<kind>: <reason>}`) while keeping standard targets and healthy experimental targets available; the `"experimental"` key is omitted when no faults occur (including when bridges are absent, missing, or disabled).

### 2.2 `start`

Request body (JSON):

- `target` *(string, required)*: Target ID from `targets` (e.g. `cli:codex`, `acp:mock`, `a2a:echo`, `<plugin>:<target>`, or `<node>/<target>`).
- `text` *(string, required)*: Self-contained task prompt.
- `folder` *(string, optional)*: Working directory (`/` absolute or `~`-prefixed). Validated against allowed roots (`PAIHUO_FOLDERS`); returns `400` if relative/missing, `403` if disallowed.
- `model` *(string, optional)*: Passed only to targets that accept it (e.g. `grokbot:desktop`, plugins declaring `model`).
- `effort` *(string, optional)*: Passed only to targets that accept it.
- `run` *(string, optional)*: Batch label recorded locally to group multiple sessions for `wait(run=...)`.
- `report` *(boolean, optional)*: When `true`, appends an instruction requesting a trailing `RESULT: <one-line conclusion>` or `RESULT: FAIL <reason>` line.

Response includes:

- `sid` *(string)*: Unique session identifier (`<node>/<sid>` for peer targets).
- `ignored` *(array of strings, optional)*: Fields supplied by the caller that the target does not support.

### 2.3 `wait`

Parameters:

- `sid` *(string)* or `run` *(string)* (one required). Unknown `run` returns `404`.
- `timeout` *(integer, optional)*: Seconds in `1..600`. Defaults: **`120`** on HTTP `GET /wait`, **`45`** on MCP `wait` (to stay inside typical client tool-call timeouts).

Terminal/attention states (`activity`):

- `processing`: Still running.
- `waiting_for_input`: Turn finished and the session accepts `/send` (or is waiting for input).
- `done`: Turn/session completed (note: for CLI targets, `done` only means the process ended — always inspect `result` to judge whether the task succeeded).
- `failed`: Turn failed (timeout, process error, protocol error, or server restart).
- `missing`: Session was not found on the backing source (e.g. vanished from Island for 15s during one poll, or removed on a peer).

Key response fields:

- `timed_out` *(boolean)*: If `true`, the task is still running; call `wait` again instead of re-dispatching.
- `attention` *(string, optional)*: Present only when action is needed. `input-required` means an A2A agent is asking a question (read with `show`, answer with `send`). Any other value indicates a user action required in Vibe Island.
- `duration_sec` *(number | null)*: Elapsed seconds to one decimal place.
- `process_exit_code` *(integer | null)*: Underlying process exit code (negative for signals), or `null` when unavailable/still running.

### 2.4 `show`

Parameters:

- `sid` *(string, required)*
- `extract` *(string, optional)*: Set to `"result"` to return only the conclusion line.
- `limit` *(integer, optional)*: Page size (`0` returns no items).
- `offset` *(integer, optional)*: Pagination offset.

Response includes `duration_sec`, `process_exit_code`, optional `attention`, and optional `files`: absolute paths of the files that a plugin handed back in the latest turn (in `logs/files/<sid>/` of the machine where it ran), or that `gemini:web` downloaded.

---

## 3. Conclusion-Only Contract (`RESULT:`)

To protect the calling agent's context window from long transcripts:

1. Full output is streamed to `logs/<sid>.md` (stderr to `logs/<sid>.stderr.log`).
2. `registry.json` and default list views (`/sessions`, `/pending`) store only the extracted conclusion line (`result`).
3. **Extraction rule (`extract=result`):**
   - Look for the last line beginning with `RESULT:`.
   - `RESULT: <conclusion>` yields `found: true`, `result: "<conclusion>"`.
   - `RESULT: FAIL <reason>` yields a failure conclusion.
   - If a turn fails or exits non-zero without a `RESULT:` line, synthesize `FAIL ...` (e.g. `FAIL exit <code>: <reason>` or `FAIL cannot start: <err>`), capped to one line (`<= 300` chars).
   - If no `RESULT:` line exists on a normal finish, return `found: false` so the caller can opt into reading paged output.
4. **Payload cap:** Non-list responses are bounded to `6000` characters (`MAX_CHARS`). For `/show`, implementations first drop `markdown` (`markdown_truncated: true`) and then drop oldest items (`truncated: true`) while guaranteeing valid JSON. `/sessions`, `/pending`, and `/targets` are never truncated.

---

## 4. Health & Degradation Semantics

`GET /health` requires no auth and returns only counts and status:

```json
{
  "status": "ok",
  "version": "0.1.0",
  "targets": {
    "island": 3,
    "acp": 2,
    "cli": 4,
    "a2a": 1,
    "grokbot": 0,
    "gemini": 0,
    "doubao": 0,
    "plugins": 1,
    "nodes": 1
  },
  "island": "ok"
}
```

Optional target status values for `island`:

- `"ok"`: Ready.
- `"missing"`: CLI not installed (`targets.island` is `null`). Not a fatal error; all other targets continue working.
- `"not_running"`: CLI installed but host app (Vibe Island) is closed (`targets.island` is `null`, includes `hint`). Not a fault.
- `"error"`: Host app is running (or state cannot be checked) and the CLI failed or timed out (`targets.island` is `null`).

---

## 5. Multi-Machine Forwarding (Single-Hop)

Peer instances are configured in `nodes.json` (`<node>/<target>`, `<node>/<sid>`).

- Requests are forwarded **at most one hop**. If a forwarded request attempts to hop again to a third node, return HTTP `400` with `error: "no second hop"`.
- `run` labels remain local to the entry node so `wait?run=` can converge across local and remote sessions.
- Node error mappings:
  - `502`: `node unreachable`, `node refused the key`, `invalid answer from node`
  - `504`: `no answer from node` (do **not** auto-retry `/start` or `/send`; inspect `/sessions` first)
  - `410`: `node is gone`

---

## 6. Adapter & External Protocol Boundaries

- **Plugins (`<plugin>:<target>`):** Out-of-process stdio JSON-RPC implementing a small subset of ACP v1 (`initialize`, `session/new`, `session/prompt`, `session/update`, `session/cancel`, `session/request_permission`). A plugin with `files: true` can hand back files as `resource_link`. Full manifest and message contract: [docs/plugins.md](docs/plugins.md).
- **ACP targets and plugins after the end of a session:** An agent that reports `sessionCapabilities.resume` or `loadSession: true` in its answer to `initialize` keeps its conversations. `/send` to an ended session then starts the agent again, opens the conversation with `session/resume` or `session/load`, and keeps the `sid`; this may take up to 75 seconds. Without either capability the answer is `410`. `/stop` returns a `note` when the conversation stays; `/archive` ends it for good.
- **A2A Server (`/a2a/<target>/`):** Exposes ACP and CLI targets over A2A 1.0 (`SendMessage`, `GetTask`, `CancelTask`, `ListTasks`) and 0.3 (`message/send`, `tasks/get`, `tasks/cancel`).
- **A2A Client (`a2a:<name>`):** Dispatches to external A2A JSON-RPC agents over HTTP(S) with Bearer token loaded from `token_file` or `token_env` (never inline).
- **Experimental bridges (`grokbot:desktop`, `gemini:web`, `doubao:desktop`):** Loopback CDP only, concurrency `1`, optional, tagged `"tier": "experimental"`. Loading and probing are strictly isolated: syntax/import/`SystemExit` errors disable only that adapter, probes run in parallel with a bounded timeout (`1.0s`), in-flight hung probes are reused without spawning duplicate threads, and faults are reported only via authenticated `/targets` (`"experimental"`) and server `stderr` (never leaked via unauthenticated `/health`). Omitted from `/targets` when absent, missing, disabled via `PAIHUO_EXPERIMENTAL`, or faulting.

---

## 7. Common HTTP Error Codes

| Status | Meaning |
| --- | --- |
| `400` | Unknown target, invalid parameters, relative/missing `folder`, unsupported `/send`, or `no second hop` |
| `401` | Missing or invalid Bearer key |
| `403` | Disallowed `folder` or rejected `Origin` header |
| `404` | Unknown `sid` or `run` |
| `409` | Turn already in progress, a command or agent from before a restart still running, or a session stopped while it was being reopened |
| `410` | Session that is archived or cannot go on, removed target, or removed node |
| `429` | Concurrency limit reached (default `4` for ACP/plugins, CLI, and A2A turns) |
| `502` | Start or reopening failed, or peer unreachable/invalid response |
| `503` | Experimental bridge unavailable (load, probe, or runtime fault) |
| `504` | Upstream timeout (Island 60s or peer node 90s) |
