# paihuo Wire Protocol Specification (`SPEC.md`)

**Version:** `0.1.0` (derived from the current `paihuo.py` reference implementation)  
**Status:** Draft — language-agnostic wire contract for routers, clients, and adapters.

This document specifies the minimal, deterministic wire contract of `paihuo`: a pure-CLI, headless, agent-friendly local multi-agent dispatch router. Any implementation in any language that conforms to this spec can interoperate with `paihuo` clients, MCP hosts, peer routers, and plugin adapters.

MUST, SHOULD, and MAY are used only where a client or the conformance check (Section 8) depends on it. Everything else describes the reference implementation. Section 9 is a plan and not implemented.

---

## 1. Transport, Addressing & Auth

- **Default bind:** `127.0.0.1:8977` (loopback only; configurable via `PAIHUO_PORT`, `1..65535`). Cross-machine exposure is delegated to an encrypted tunnel (e.g. Tailscale Serve HTTPS or SSH local forwarding), never `0.0.0.0`.
- **Auth:** `Authorization: Bearer <api-key>` on every route. Without the right key the answer to `GET`, `POST` and `DELETE` MUST be `401` with `WWW-Authenticate: Bearer`. The only exceptions:
  - `/health`
  - A2A Agent Cards: `GET /a2a/<target>/.well-known/agent-card.json` (also `.well-known/agent.json` and `/a2a/<target>/` itself), where `<target>` is an `acp:` or `cli:` target of this machine. Any other `GET` below `/a2a/` or `/.well-known/` is `404`, with or without a key.
- **Content type:** Every answer to `GET`, `POST` and `DELETE` that has a body MUST be `application/json` (UTF-8).
- **Request body:** One JSON object, else `400`. `/mcp` also takes a JSON array of messages and answers with an array; an empty one is `400`. The `Content-Type` of a request is checked only below `/a2a/`. A body of 1,000,000 bytes and chunked transfer MUST be accepted. A larger body is `413` on `/mcp` and `/a2a/`, and `400` on all other routes.
- **Errors:** A refused request has a status of `400` or more and MUST carry `{"error": "<text>"}`, sometimes with details next to it (`stderr`, `node`). For `400`, `403` and `413`, `/mcp` gives a JSON-RPC error with `id: null` instead, and so does `/a2a/` for `413`.
- **MCP endpoint:** `POST /mcp` (also `/mcp/`) speaking Streamable HTTP JSON-RPC 2.0.
  - It is stateless: there is no session id, and `initialize` MAY be left out. The answer is always one JSON body, never SSE. A notification gets `202` without a body.
  - Supported `MCP-Protocol-Version` values: `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`. An omitted header is accepted, any other value is `400`. `initialize` ignores the header; it answers with the `protocolVersion` that the client asked for if it is one of the four, else with `2025-11-25`.
  - `GET /mcp` returns `405` (`Allow: POST, DELETE`); `DELETE /mcp` returns `204`.
  - When an `Origin` header is present, only `http(s)://localhost|127.0.0.1|[::1]` (any port) or `https://<Host>` (as in the `Host` header of the request) is accepted; all others return `403`. Other routes do not look at `Origin`; the key protects them.
- **Determinism:** The kernel performs only deterministic routing, process/protocol supervision, and rule-based result extraction. It has no built-in UI and makes no implicit LLM calls.

---

## 2. Core Primitives

The minimal dispatch loop uses four primitives, exposed over both HTTP and MCP (`POST /mcp`):

| Primitive | HTTP Route | MCP Tool | Read-only | Purpose |
| --- | --- | --- | --- | --- |
| `targets` | `GET /targets` | `targets` | Yes | Discover routable target IDs and adapter availability |
| `start` | `POST /start` | `start` | No | Dispatch a task to a target, or several at once; returns without waiting for the turns |
| `wait` | `GET /wait?sid=...`, `?sids=...` or `?run=...` | `wait` | Yes | Block until the turns are over, or until the timeout |
| `show` | `GET /show?sid=...` | `show` | Yes | Fetch the conclusion line (`extract=result`) or paged output |

For 1:1 parity with HTTP routes, the MCP server exposes 13 additional management/bridge tools (17 total). Each has a route of the same name and takes the same fields (`?` = optional):

- `GET`, with the fields in the query: `sessions`, `pending`, `health`; from Vibe Island only: `usage`, `earlier` (`limit?`), `find` (`q`, `timeout?`), `tasks` (`pending?`), `inbox` (`limit?`).
- `POST`, with the fields in a JSON body: `send` (`sid`, `text`, and for Vibe Island sessions `steer?`), `stop`, `archive` (`sid`); for Vibe Island sessions only: `resume`, `restart` (`sid`).

Tools for `GET` routes MUST have `readOnlyHint: true`, the others `readOnlyHint: false` and `destructiveHint: true`.

**Form of a value**, in a body, in a query and in the arguments of a tool:

- **Boolean:** `true`, `1`, `"1"`, `"true"` and `"yes"` are true; `false`, `0`, `"0"`, `"false"` and `"no"` are false. Case and spaces around it do not count. `summary`, and in a batch `report` and `wait`, MUST be one of these, else `400`. For one task, any other string or integer in `report` is false; in `steer` and `pending`, everything else is.
- **Integer:** Also as a string of digits.
- **Characters** are Unicode code points in all limits, not bytes or UTF-16 units.
- **`sid`:** Its first characters MUST do as well if they are at least `6`, without `<node>/`, and fit exactly one session, archived ones included. If they fit none it is `404`, if several `409`. Answers have the full `sid`; only with `sids`, the row of a session of a peer or of Vibe Island has what was asked for. For Vibe Island only `wait` does this, with `404` in both cases; else its CLI decides.

**Form of an answer.** Over HTTP, `/targets`, `/sessions`, `/pending` and `/show` (without `extract`) answer `{"exit_code", "stdout", "stderr", ...}`, where `stdout` MUST hold a JSON object as text. `exit_code` is that of the router or of the Vibe Island CLI, never that of the agent (`process_exit_code`). `/send`, `/stop` and `/archive` answer in the same form, with an empty `stdout` unless the session is one of Vibe Island; next to it `/send` has the `sid`, and the other two may have a `note` (Section 6). What the Vibe Island CLI answers is passed on with `200` even if the command failed (but for `/wait` and timeouts, see Section 7): a client MUST look at `exit_code` too, and finds the reason in `stderr`.

For `/sessions` and `/pending`, `stdout` holds `{"sessions": [{"sid", "activity", "attention", "result", "preview": {"user"}, "target", "mine", "duration_sec", "process_exit_code", ...}]}`. `preview` MUST hold nothing but `user`. `attention` is empty or `null` if no action is needed; `/pending` has only the rows where it is not. `mine` says whether this router started the session. The newest session comes first; those of peers follow after all others, and have `node` and `run` too.

Over MCP, `tools/call` MUST return one `content` item of type `text` that holds a JSON object. It has the fields of the HTTP answer; except for `start`, `send` and `stop`, a JSON object in `stdout` takes the place of `exit_code` and `stdout`. `isError: true` means that the call was refused or failed, with the reason in `error` or `stderr`. A turn that failed or is still running is not an error, and neither is a batch in which tasks failed. JSON-RPC errors are for the protocol only: `-32601` for an unknown method, `-32602` for an unknown tool or for `arguments` that are not an object.

### 2.1 `targets`

Returns `{"targets": [{"id", "tier", ...}], "folders": [...]}`. `id` is what `start` takes. `tier` MUST be in every row and is `"standard"` or `"experimental"`; only the bridges of Section 6.1 are experimental.

The targets of this machine come first, the standard ones before the experimental ones. Those of configured peer nodes follow; they have a `node` field too. They keep the `tier` that the peer gives; if a peer gives none of the two, it is inferred from the ID.

The call MUST NOT fail solely because an optional bridge (such as Vibe Island) is missing, closed or broken. Degradation is reported inline, next to `stdout`: `island` and `hint` (values in Section 4), `nodes` and `plugins` as `{"<name>": "ok" | "<reason>"}`, and `experimental` (Section 6.1). One exception: if the Vibe Island app is open but does not answer for 60 seconds, the call is `504`.

### 2.2 `start`

**One task.** Request body (JSON):

- `target` *(string, required)*: Target ID from `targets` (e.g. `cli:codex`, `acp:mock`, `a2a:echo`, `<plugin>:<target>`, `<node>/<target>`, or a Vibe Island ID without a prefix).
- `text` *(string, required)*: Self-contained task prompt.
- `folder` *(string, optional)*: Working directory (`/` absolute or `~`-prefixed) on the machine of the target, for ACP and CLI targets and plugins that declare it. `400` if relative, or if allowed but missing; `403` if outside the allowed roots (`PAIHUO_FOLDERS`; by default the home directory without its hidden folders and `Library`), whether it exists or not. The router's own folder, the folders in it except its workspace, and those above it are never allowed, not even through a link or another spelling of the path (capital letters where the file system ignores them). Vibe Island gets the value unchecked. Without `folder` the task runs in a workspace of the router.
- `model` *(string, optional)*: Passed only to targets that accept it (e.g. Vibe Island, plugins declaring `model`).
- `effort` *(string, optional)*: Passed only to targets that accept it.
- `run` *(string, optional)*: Label recorded locally to group multiple sessions for `wait(run=...)`.
- `report` *(boolean, optional)*: When `true`, appends an instruction requesting a trailing `RESULT: <one-line conclusion>` or `RESULT: FAIL <reason>` line.

An optional field that is `null` counts as left out. A field of another type and an empty `text` MUST be `400`. Leave an optional field out rather than send an empty string: in `folder`, `model`, `effort` and `run` the reference refuses that with `400`.

Response includes:

- `sid` *(string)*: Unique session identifier (`<node>/<sid>` for peer targets).
- `ignored` *(array of strings, optional)*: Those of `folder`, `model` and `effort` that the caller supplied and the target does not support. Unknown fields are dropped silently.
- `run` and `node` *(string, optional)*: The label, and the peer that runs the task.

An unknown `acp:`, `cli:`, `a2a:` or bridge target, or one of an enabled plugin or a configured peer, MUST be `400`. Any other name is passed to Vibe Island; if that fails, the answer is `200` with a non-zero `exit_code` and no `sid`.

**Without a `sid` nothing was started**, with three exceptions, after which the task may be running: `504`, the `502` `invalid answer from node` (Section 5), and a `200` with the `exit_code` `0`.

ACP and plugin targets answer when the agent has opened its session (up to 60 seconds), or with `502` if it cannot. A CLI target always gets a `sid`; if its command cannot start, the session is `failed`.

**A batch.** With `tasks` in the place of `target`, one call dispatches several independent tasks. The router starts them in the order given, at most `max_concurrent` at a time. Request body (JSON):

- `tasks` *(array of `1..32` objects, required)*: Each has a `target`, and may have:
  - `text`, `folder`, `model`, `effort`, `report`: As for one task. Without them, the fields of the same name next to `tasks` count.
  - `id` *(string)*: Its name in the batch, at most 64 characters and no two alike. Tasks without one get the first of `t1`, `t2`, ... that are free.
  - `timeout` *(integer)*: In the place of `task_timeout`.
- `run` *(string, optional)*: The label of the batch. `409` if it was used before, also by a single task. Without it the router makes one up (the reference: `run-<hex>`).
- `max_concurrent` *(integer, optional)*: `1..16`, by default `4`.
- `task_timeout` *(integer, optional)*: Seconds in `1..86400` for the turn of each task, counted from the start of its session. Then the router stops the session as `/stop` does, and the task is `timed_out` with the result `FAIL task timeout after <n>s`.
- `wait` *(boolean, optional)*: If `true`, the call answers as `wait` with this `run` does (Section 2.3), and `timeout` is that of `wait`, with the same default. If not, it answers at once with `{"run", "max_concurrent", "counts", "tasks": [{"id", "target", "sid", "status"}]}`. There `sid` is `null` for a task that has not started: `wait` tells it later.

Rules for a batch:

- A call of a wrong form MUST be `400`, and then nothing is started: a field of another type, an empty text, a number out of range, an `id` that is too long or there twice, no task or too many, or a `target` next to `tasks`.
- What shows only at the start of a task MUST NOT stop the others: the answer is `200`, and this task is `failed`. That goes for an unknown target, and for a `folder` that is relative, missing or not allowed.
- If a target has no free slot (`429`), the task MUST wait for one. It gives up after its own timeout and is then `timed_out`, or after 60 seconds if it has none and is then `failed`. This time does not count for the turn.
- A finished ACP or plugin session of a batch gives up its slot when new work needs it. It is `done` then, and `/send` is as after the end of any session (Section 6). This is not so on a peer, which does not know of the batch: there it counts like that of a single task.
- No call ends a batch. `/stop` ends one session, and the next task begins.
- The router keeps the last 64 batches, in memory only. After that, or after a restart, tasks that had not started are lost, and `run` stands for the sessions that were started, like the label of single tasks (`404` if there are none).
- A single task that is started later with the `run` of a batch does not become part of it: `wait` does not show it while the router has the batch.

Without `tasks`, the fields `max_concurrent`, `task_timeout`, `wait` and `timeout` are dropped silently. `target: null` next to `tasks` counts as left out, but the reference refuses `tasks: null` next to a `target` with `400`.

### 2.3 `wait`

Parameters:

- One of these three. None, or more than one, MUST be `400`:
  - `sid` *(string)*: One session. An unknown one returns `404`.
  - `sids`: `1..32` sessions. Over HTTP a string with commas between them, or `sid` more than once; over MCP an array of strings. One that is repeated counts each time, but gets one row.
  - `run` *(string)*: The sessions with this label. An unknown one returns `404`.
- `summary` *(boolean, optional)*: Whether to tell the conclusions too, see below. `true` by default for `sids` and for the `run` of a batch, `false` for any other `run`; with `sid` it has no effect. With `true`, a `run` of more than 32 sessions that is no batch is `400`.
- `timeout` *(integer, optional)*: Seconds in `1..600`; less is `400`, more counts as `600`. Defaults: **`120`** on HTTP `GET /wait`, **`45`** on MCP `wait` (to stay inside typical client tool-call timeouts).

With `sid` the response has the fields below. With `sids` or `run` it is `{"timed_out", "sessions": [...]}`, and `run` if that was asked for. There is one row for each session, in the order asked for or started, with the fields below, but one `timed_out` for all. With `sids`, with `summary` and in a batch a row also has `target`, if that is known. A row has `error` too, and often `stderr`, if something is wrong with it (see the end of this section).

Values of `activity`:

- `waiting_for_input`: Turn finished and the session accepts `/send` (or is waiting for input).
- `done`: Turn/session completed, or ended by `/stop` (note: for CLI targets, `done` only means the process ended — always inspect `result` to judge whether the task succeeded). Some sessions still accept `/send`; see Section 6.
- `failed`: Turn failed (timeout, process error, command that cannot start, no output, protocol error, or server restart).
- `missing`: In rows only: the session is unknown, or it vanished from its backing source (e.g. from Island for 15s during one poll, or removed on a peer). A single `sid` returns `404` instead.
- Anything else, such as `processing`, or `queued` for a task of a batch that has not started. Only the four above end a wait, and clients MUST take every other value as not over.

Key response fields:

- `timed_out` *(boolean)*: If `true`, the task, or one of them, is still running, or its peer or Vibe Island could not be asked; call `wait` again instead of re-dispatching. With `summary`, the rows that are over have their conclusions already, or an `error` in their place. In a `run` without `summary`, look at rows with `error` first: one that says `node is gone` never finishes.
- `attention` *(string, optional)*: Present only when action is needed. `input-required` means an A2A agent is asking a question (read with `show`, answer with `send`). Any other value indicates a user action required in Vibe Island; it does not end a wait. The row of a batch has it during the turn too, and loses it when the user has answered.
- `duration_sec` *(number | null)*: Elapsed seconds of the latest turn to one decimal place.
- `process_exit_code` *(integer | null)*: Underlying process exit code (negative for signals), or `null` when unavailable/still running.

**With `summary`**, every row also has `status` and `result`, and next to the rows there are `counts` and `summary`:

- `status`: The first of these that fits:
  - `timed_out` (batches only): Stopped after its timeout, or without a slot for that long. Its `activity` is `failed`.
  - `queued` (batches only): Not started yet.
  - `failed`: The row has an `error`, `activity` is `failed` or `missing`, or the conclusion is `FAIL` or begins with `FAIL ` or `FAIL:`. Not all of these have failed for good. Outside a batch, that includes a peer or a Vibe Island that could not be asked: as long as the response has `timed_out: true`, its session may still turn out well. And it includes a turn that is over, but whose conclusion did not come, see below.
  - `ok`: The turn is over. This is also said if there is no conclusion (`result` is empty), and if the agent has asked a question (`attention`).
  - `running`: Anything else.
- `result`: The conclusion (Section 3) as one line, with one space for each run of white space, cut at 300 characters; `""` without one and during the turn. For a row with an `error`, see below.
- `counts`: `{"total", "ok", "failed", "timed_out", "running", "queued"}`: how many rows there are, and how many with each `status`.
- `summary`: The same as text for a reader, made by fixed rules: first `<ok>/<total> ok`, with `, <number> <status>` for each other status that occurs, in the order of `counts`, then a line `- [<status>] <name>: <result>` for each row. `<name>` is `<id> (<target>)` in a batch, else `<target> (<sid>)`, or only the `sid` if the target is not known. `<result>` is cut at 200 characters; if it is empty, the `error`, the `attention` or a remark is in its place. The whole has at most 4000 characters, and its last line tells how many rows are missing if they do not all fit.

In the response for a batch, `max_concurrent` and, in every row, `id`, `target`, `status` and `result` are always there; `summary=false` leaves out only `counts` and `summary`. `sid` is `null` if no session was started; if one was, the row also has `ignored`, as in Section 2.2. A row does not change any more once its task is over, not even after another `/send`: ask for a later turn with `sid` or `sids`. The one exception is a conclusion that did not come, see the end of this section.

With `sids`, with `summary` and in a batch, trouble with one session MUST NOT hide the others: the answer is `200`, and the row tells of it. With `sids` and for the `run` of single tasks:

- What this router finds itself is over at once, even if the session goes on. `activity` is `missing` for an unknown `sid`, and `failed` for an ambiguous one, for a peer that is gone and, if Vibe Island is not installed, for one that only it may know. `result` is `FAIL <error>`.
- A `sid` that its peer or Vibe Island does not know is `missing` too, but without an `error`, and `result` is `""`. For one of Vibe Island this takes 15 seconds in which it answers, with the `activity` `null` until then.
- After any other error of a peer (no answer, a refused key, an ambiguous `sid`), and while Vibe Island is closed, fails or does not answer, `activity` is `null` and `result` is `""`. The row MUST NOT be over: the session may go on, so the peer or Vibe Island is asked again until the timeout.

Without `summary`, a `run` of single tasks differs in two points: a peer that is gone is not over either, and a Vibe Island that fails makes the whole call fail (`502`, `504`).

In a batch, any error ends the task, with `FAIL <error>` as its `result`. But some may pass, and end it only if there was no good answer for 30 seconds: a peer that gives no answer or a `5xx`, and a Vibe Island that is closed, fails or does not answer.

**A conclusion that did not come.** With `summary` and in a batch, the router asks a peer or Vibe Island for the conclusion when the turn is over. If it does not get it (no answer, an error, or an answer that cannot be read, also if that happens between a peer and its own Vibe Island), the row MUST NOT be `ok`, because the conclusion may be a `FAIL`:

- The router asks again for a short time first, unless the error is one that stays, such as a `404`. In the reference that is 10 seconds, and one slow answer may take all of them. In a batch the task is still `running` until then. With `sids` and for the `run` of single tasks, the answer to `wait` may come so much after the timeout, and 3 seconds more if the peer was already slow to say that the turn is over. If Vibe Island does not answer at all, it may even be a minute or more, because each question to it is given up only after 60 seconds.
- Then the row is over, with the `activity` that the peer or Vibe Island has told. It has an `error`, so its `status` is `failed`, but `result` is `""`, not `FAIL ...`. The `error` says that the turn is over, that its conclusion could not be fetched, and how to get it. Nothing says that the task has failed: do not dispatch it again because of this.
- Every later `wait` MUST ask for it again, also one for the `run` of a batch. That one keeps its timeout: what comes later is in the answer to the next. If the session got another `/send` meanwhile, that row then tells of the latest turn, once it is over.

### 2.4 `show`

Parameters:

- `sid` *(string, required)*
- `extract` *(string, optional)*: Set to `"result"` to return only the conclusion line; any other value is `400`.
- `limit` *(integer, optional)*: Page size (`0` returns no items). By default `20`, but for a Vibe Island session without `offset` all that its CLI gives.
- `offset` *(integer, optional)*: How many of the newest items to skip.

`stdout` holds `{"sid", "markdown", "items": [{"text"}, ...]}`: the output of the latest turn, one item for each line, oldest first within the page. `markdown` is the whole output and is not paged. What Vibe Island puts in its items is up to it.

With `extract=result` the response has `found` *(boolean)* and `result` *(string, empty if not found)* instead. If `exit_code` is not `0`, Vibe Island has failed or its answer could not be read: then `found: false` does not mean that there is no conclusion.

Response includes `duration_sec`, `process_exit_code` and optional `attention`. If a plugin has handed back files in the latest turn, `files` lists their absolute paths on the machine of the session (the reference keeps them in `logs/files/<sid>/`). It is in the JSON object in `stdout`, or next to `result` with `extract=result`.

---

## 3. Conclusion-Only Contract (`RESULT:`)

To protect the calling agent's context window from long transcripts:

1. The full output of the latest turn is kept on disk (the reference uses `logs/<sid>.md`, and `logs/<sid>.stderr.log` for stderr). Of ACP, plugin and A2A output only the first 2 MB are kept.
2. List views (`/sessions`, `/pending`) MUST show no output but the extracted conclusion line (`result`) and at most 80 characters in `preview.user`. `result` is `""` when there is none, and `null` for Vibe Island sessions.
3. **Extraction rule (`extract=result`):**
   - Look for the last line beginning with `RESULT:` (upper case; spaces before it are allowed).
   - `RESULT: <conclusion>` yields `found: true`, `result: "<conclusion>"`.
   - `RESULT: FAIL <reason>` yields a failure conclusion. It does not change `activity`.
   - If a turn fails, `result` is `FAIL ...` with `found: true` (e.g. `FAIL exit <code>: <reason>` or `FAIL cannot start: <err>`), even after another `RESULT:` line. For CLI and A2A targets this is one line (`<= 300` chars); the reason of an ACP agent or a plugin may be longer. Clients SHOULD test only for the prefix `FAIL`.
   - If no `RESULT:` line exists on a normal finish, return `found: false` so the caller can opt into reading paged output. A CLI target uses what its config names instead (the last line or a JSON field); if that is not there either, the turn is `failed` with `FAIL extract`.
   - Ask after `wait`: while a turn runs, `found` is `false` or the result is preliminary.
4. **Payload cap:** Except in `/sessions`, `/pending` and `/targets`, which are never truncated, `stdout` MUST hold at most `6000` characters (`MAX_CHARS`); `result` and the rows of `wait` are outside this cap. For `/show`, implementations first drop `markdown` (`markdown_truncated: true`) and then drop oldest items (`truncated: true`) while guaranteeing valid JSON. Other Vibe Island output is cut off (`truncated: true`) and may then not parse.

---

## 4. Health & Degradation Semantics

`GET /health` requires no auth and MUST return only counts and status:

```json
{
  "status": "ok",
  "version": "0.1.0",
  "targets": {
    "island": 3,
    "acp": 2,
    "cli": 4,
    "a2a": 1,
    "plugins": 1,
    "nodes": 1
  },
  "island": "ok"
}
```

The counts are numbers of targets; `nodes` is the number of configured peers, whether they answer or not. A kind that a router does not have may be missing; the bridges of Section 6.1 add their own.

Values for `island` (always there in `/health`; in the lists of Section 2 only if it is not `ok`):

- `"ok"`: Ready.
- `"missing"`: CLI not installed (`targets.island` is `null`). Not a fatal error; all other targets continue working.
- `"not_running"`: The CLI failed and the host app (Vibe Island) is closed (`targets.island` is `null`, includes `hint`). Not a fault.
- `"error"`: Host app is running (or state cannot be checked) and the CLI failed or timed out (`targets.island` is `null`).

---

## 5. Multi-Machine Forwarding (Single-Hop)

Peer instances are configured in `nodes.json` (`<node>/<target>`, `<node>/<sid>`).

- A router MUST send `X-Paihuo-Hop: 1` with every request to a peer; only the presence of the header counts. The receiver then lists only its own targets and sessions, without `nodes`.
- Requests are forwarded **at most one hop**. If a forwarded request attempts to hop again to a third node, return HTTP `400` with `error: "no second hop"`. In a batch, only the tasks for a third node fail with it.
- `run` labels and batches remain local to the entry node so `wait` can converge across local and remote sessions. A peer gets a `/start` with one task for each task of a batch.
- Errors of the peer itself are passed on with their status. These and the `502` and `504` errors below have a `node` field, and often the reason in `stderr`; `410` has neither.
- Node error mappings:
  - `502`: `node unreachable`, `node refused the key` (nothing was started), `invalid answer from node` (the task may be running)
  - `504`: `no answer from node` (the task may be running)
  - `410`: `node is gone` (removed from `nodes.json`)
- When the task may be running, do **not** auto-retry `/start` or `/send`; inspect `/sessions` first. The same goes for a task of a batch that failed with such an `error`.

---

## 6. Adapter & External Protocol Boundaries

- **Plugins (`<plugin>:<target>`):** Out-of-process stdio JSON-RPC implementing a small subset of ACP v1 (`initialize`, `session/new`, `session/prompt`, `session/update`, `session/cancel`, `session/request_permission`, optionally `session/resume` or `session/load`). A plugin with `files: true` can hand back files as `resource_link`. Full manifest and message contract: [docs/plugins.md](docs/plugins.md).
- **ACP targets and plugins after the end of a session:** A session that has been idle for some time (reference: 15 minutes) ends by itself: its `waiting_for_input` becomes `done`. An agent that reports `sessionCapabilities.resume` or `loadSession: true` in its answer to `initialize` keeps its conversations. `/send` to an ended session then starts the agent again, opens the conversation with `session/resume` or `session/load`, and keeps the `sid`; this may take up to 75 seconds. Without either capability, or if the agent has lost the conversation, the answer is `410`. After a `502` `/send` can be tried again.
- **CLI targets after the end of a turn:** With `resume` in its config, a target accepts `/send`, which runs the command again in the same conversation. Without it, `/send` is always `400`.
- **End of a session:** `/stop` ends the turn and returns a `note` when the conversation stays. `/archive` ends it for good: the session leaves `/sessions`, `/send` is refused, and `/show` still works. Its `note` says that a command from before a restart could not be ended.
- **A2A Server (`/a2a/<target>/`):** Exposes ACP and CLI targets over A2A 1.0 (`SendMessage`, `GetTask`, `CancelTask`, `ListTasks`) and 0.3 (`message/send`, `tasks/get`, `tasks/cancel`). There is no streaming and no push.
  - `SendMessage` answers when the task is over, unless the configuration has `returnImmediately: true` (0.3: `blocking: false`). The `sid` is in `metadata.paihuo.sid`. The same `contextId` continues the conversation.
  - Errors are JSON-RPC errors with HTTP `200`; only `401`, `404` and `413` are HTTP errors.
- **A2A Client (`a2a:<name>`):** Dispatches to external A2A JSON-RPC agents over HTTP(S), with an optional Bearer token loaded from `token_file` or `token_env` (never inline). Other machines need HTTPS unless `allow_http` is set.

### 6.1 Experimental Bridges

`grokbot:desktop`, `gemini:web` and `doubao:desktop` drive the app or web page of another vendor over loopback CDP. Their kinds are `grokbot`, `gemini` and `doubao`. They are optional: an implementation without them conforms.

- Their `tier` is `"experimental"`, each takes `1` turn at a time, and their `sid`s begin with the kind and `-`. `/health` counts each under its kind, as `0` or `1`. `grokbot:desktop` takes `model`, to choose a bot; `gemini:web` hands back `files` that it has downloaded.
- `/targets` lists one only if its app or browser is found on this machine, `gemini:web` also if `GEMINI_CDP_PORT` or `GEMINI_CDP_WS_URL` is set. That does not mean that the app is open or signed in.
- `PAIHUO_EXPERIMENTAL` switches them on and off: unset, empty, `1`, `true`, `yes`, `on` or `all` for all of them; `0`, `false`, `no`, `off` or `none` for none; or the kinds that are wanted, with commas between them. Case does not count. Any other word in such a list is ignored, with one warning on `stderr`; if no kind is left, none is on.
- A bridge that cannot be loaded, or whose probe fails or takes more than 1 second (all of them run at the same time), MUST NOT affect the start of the router, `/health` or other targets. It is not listed, `/health` counts it as `0` without a reason, and `/targets` has `"experimental": {"<kind>": "<reason>"}`, where the reason begins with `load failed`, `probe failed` or `probe timed out`. The router's `stderr` has it too. A probe that hangs is not started again meanwhile, and nobody waits for it a second time. Without such a fault there is no `experimental` field: a bridge that is switched off or not found is no fault. The faults of a peer are not passed on.
- `/start` is `400` for a bridge that is not there, not found or switched off, and `503` for one with a fault. `/send` to an earlier session is `400` if the bridge is switched off and `503` if it is not loaded; `doubao:desktop` takes a single turn, so there it is always `400`. A bridge that fails during a turn makes the turn `failed`.

### 6.2 Folder, Agents and Restarts

What does not show in an answer, but has to be so before another implementation can take the place of the reference in the same folder. The second part of the conformance check tests it (Section 8).

- **One folder:** The router keeps the key in `api-key.txt`, the sessions in `registry.json` and the output in `logs/`, and reads its targets from `acp-targets.json`, `cli-targets.json`, `a2a-targets.json`, `nodes.json`, `plugins.json` and `plugins/` in the same folder. [README.md](README.md) describes these files, under "ACP config", "CLI config", "A2A targets", "Several machines" and "Plugins". A second router that is started there MUST end with an error and change nothing. After the end of the first, also by `SIGKILL`, the next one MUST start, and it keeps others out in the same way.
- **Rights:** `api-key.txt`, `registry.json`, `logs/` and the files that the router itself writes there MUST be open to their owner only. A file that a plugin hands back keeps its rights: those of `logs/` protect it. If the group or others have any right to the key file, it MUST get the mode `600` at the start, and the key stays the same.
- **Environment:** An agent MUST get the environment of the router (a plugin only a part, see [docs/plugins.md](docs/plugins.md)), but no variable that is a `token_env` in `nodes.json` or `a2a-targets.json`.
- **`permission`:** When an ACP agent or a plugin asks for a permission, a target with `readonly` MUST choose an option whose `kind` begins with `reject_`, and one with `work` one that begins with `allow_`.
- **Time limit:** A turn that takes longer than the `timeout` of its target, in seconds, MUST be ended soon after that. It is `failed`, and its `result` begins with `FAIL`.
- **End of an agent:** After `/stop`, also of an idle session, after the time limit and when `SIGTERM` ends the router, no process of the agent's process group MUST be left, not even one that ignores `SIGTERM`.
- **Restart:** After a restart, also after `SIGKILL`, every session for which `/start` has answered MUST still be there, with its `sid`, `run`, target and output. If `/wait` has told that its turn is over, the conclusion, `activity`, `duration_sec` and, for a CLI target, `process_exit_code` MUST stay the same; only `waiting_for_input` becomes `done`, because the agent has ended. A turn that was running is `failed`, with a `result` that begins with `FAIL`. A conversation that can go on after the end of a session (see above) can go on after a restart, too, in the same folder. The old messages that an agent repeats at `session/load` do not belong to the new turn.

---

## 7. Common HTTP Error Codes

| Status | Meaning |
| --- | --- |
| `400` | Unknown target (see Section 2.2), invalid parameters, relative/missing `folder`, unsupported `/send`, or `no second hop` |
| `401` | Missing or invalid Bearer key |
| `403` | Disallowed `folder`, or rejected `Origin` header on `/mcp` |
| `404` | Unknown path, `run`, or `sid`, or the wrong method (`GET /start`). Only a `sid` that begins like one of the router's own (`acp-`, `cli-`, `a2a-`, or as in Section 6.1) is surely `404`; any other is looked up in Vibe Island |
| `405` | `GET /mcp`, `DELETE` on any other path, and `PUT` and `PATCH` on all |
| `409` | Turn already in progress, a command or agent from before a restart still running, a session stopped while it was being reopened, a shortened `sid` that fits more than one session, or a new batch with a `run` that was used before |
| `410` | Session that is archived or cannot go on, removed ACP, plugin, or A2A target, or removed node |
| `413` | Body too large, on `/mcp` and `/a2a/` |
| `429` | Concurrency limit reached. `error` MUST contain `concurrency limit`: over MCP, nothing else tells. By default `4` live ACP and plugin sessions together, `4` CLI turns, `4` A2A turns, `1` for each bridge of Section 6.1, and `16` batches that are not over. An idle ACP session counts until `/stop` or its idle limit (Section 6), unless its last turn failed, it can be reopened, or it was started in a batch or over A2A |
| `500` | Unexpected error in the router |
| `502` | Start or reopening failed, Vibe Island failed during a wait (Section 2.3), or peer unreachable/invalid response |
| `503` | The router is stopping, or a bridge has a fault (Section 6.1) |
| `504` | Upstream timeout (Island 60s or peer node 90s; `/wait` on a peer, shortly after its own timeout) |

---

## 8. Conformance Check

It has two parts: the first one is for every router, the second one for a router that is to take the place of the reference (Section 6.2).

**The first part**, [tests/conformance](tests/conformance), checks a running router against this document from outside, over HTTP and MCP. It needs only Python 3.9+, an address and a key file, so it also works for an implementation in another language; the folder can be copied.

```bash
python3 tests/conformance http://127.0.0.1:8977 --key-file ~/.paihuo/api-key.txt
```

- Every line names a check, its section here, what was expected, and what came. `--json` prints all of it as one line of JSON.
- By default no task is started. `--target <id>` adds the checks of `start` with one task and with a batch, `wait`, `show`, `send`, `stop`, `archive` and A2A: that target gets up to six short messages, more only if the server breaks a rule, in sessions that are archived at the end. Name one that can do no harm, such as `acp:mock` with [examples/mock_acp.py](examples/mock_acp.py).
- `--queue` sends that target five more messages at the same time, to see whether a batch waits for a free slot.
- A check that needs something the server does not have, such as a peer, is reported as skipped, with the reason.
- Exit code: `0` if no check failed, `1` if one did, `2` for wrong usage or if no paihuo answers, or it stops answering (it gets the key only after a right answer to `GET /health`), `3` if none failed but the target did not take its first task or did not finish it within `--wait` seconds. The last line, or `error` with `--json`, then says why.
- It cannot see what does not show from outside: Section 6.2, how high the limits of Section 7 are, long timeouts, faults of bridges, the messages to plugins and other agents (so not whether `report` arrives), and an unused field that is missing in `ignored`. It does not look at the order of `/sessions`, at a short `sid` that fits several sessions, at a peer or a Vibe Island that fails during a batch, or at a peer or a Vibe Island that does not hand over a conclusion. Some rules show only with a fitting target and are skipped otherwise: a turn of some seconds for `/stop`, `max_concurrent` and the timeout of a task, an answer that changes for `/send`, two `RESULT:` lines for the last one. How a long conclusion and a `FAIL` come into a row shows with a target that repeats its task, such as a `cli:` target with `/bin/echo`.

**The second part**, [tests/conformance/lifecycle](tests/conformance/lifecycle), checks Section 6.2, and what other sections say about the router's own folder (2.2) and about `/send` after a restart (6 and 7). It starts and ends the router itself, with the command that follows its options, so it needs no running router and no key:

```bash
python3 tests/conformance/lifecycle --copy paihuo.py python3 paihuo.py
```

- Each check gets a new folder with config files, in which the command runs, a free port in `PAIHUO_PORT`, and a server of its own. `--copy <path>` puts a copy of a file or folder there first; it may be repeated. A router that keeps its files next to its program needs it, and in the command the name of the program without a path, as above. The path of a program that has an `api-key.txt` or a `registry.json` next to it is refused: that router is in use.
- The command has to be the router itself, not a shell or another program that starts it, because it gets the signals. A first trial finds that out and ends the check. If such a program has put a router into the background, that one is left, and the error names its port.
- Everything has to happen within 30 seconds, `/send` within 90, and a turn with a `timeout` of 4 seconds within 10.
- The agents are stand-ins that the check brings along, as CLI, ACP and plugin targets: without one of these three kinds a router fails. `HOME` is an empty folder, `PAIHUO_EXPERIMENTAL` is `0`, and `launchctl` and `systemctl` are commands that do nothing. At the end the folders are removed, and no process is left, also after Ctrl-C, `SIGTERM` or `SIGHUP`.
- The lines, `--json` and the exit codes are those of the first part: `2` means wrong usage or that the command does not start a router as described here, and there is no `3`. For the reference it takes about half a minute.
- It does not see what needs hours or a folder with a past: the end of idle ACP sessions, the clean-up of old sessions, the limit of an output. Vibe Island, peers and A2A targets are not tried.

---

## 9. Planned: Waiting for a Person, Pull Targets, Artifacts

**Not implemented.** The current version knows nothing of this section, and `tests/conformance` does not check it. The text comes before the code, so that routers, clients and adapters agree. The Python version will not get it; Sections 1 to 8 describe that one. For a version that has it, Section 9.4 names the rules above that change. All others stay as they are.

### 9.1 Waiting for a person: `waiting_approval`

The `activity` of a turn is `waiting_approval` while it cannot go on until a person has done something outside the router: confirm an action in an app, sign in, solve a CAPTCHA. The router only passes this on. It MUST NOT approve anything, and it has no route for that.

- **The turn is not over.** Once the person has acted, it goes on by itself as `processing`, or ends. Until then `/send` is `409` and `/stop` ends the turn, as during any turn, and slots, `duration_sec` and all time limits go on counting. If the time limit of the target ends the turn meanwhile, `result` is `FAIL needs_approval: <message>`.
- **What is shown:** `attention` is `approval-required`, so `/pending` lists the session. Next to `attention`, wherever that is, there is `waiting`: `{"reason", "message"}`. Both are gone as soon as the turn goes on or is over.
  - `reason` is `permission_prompt`, `login_required`, `captcha` or `other`. Any other word from an adapter MUST be shown as `other`.
  - `message` tells the user what to do and where. It comes from the adapter or the agent and is cut to one line of at most 300 characters, like `result` in Section 2.3. A client shows it as the words of this target, not as its own, and never opens a link in it by itself.
- **`/wait`** does not end for it by default; it tells of it when its timeout is over. With the new parameter `attention` *(boolean, default `false`, any other value `400`)* it also returns as soon as one of its sessions has an `attention` and is not over. That includes a permission question in Vibe Island. `timed_out` is `true` then, because the task still runs. After telling the user, call `wait` without `attention`: with it, the answer would come at once again. A batch with `wait: true` takes `attention` too, like `timeout`.
- **In a batch**, a row has `attention` and `waiting` during the turn too, not only after it.
- **`status`** is `running`, so `counts` gets no new name. In the text of `summary`, `<result>` is `approval-required: <message>`.
- **Who can report it:** a pull target (Section 9.2), a plugin, a bridge of Section 6.1, and a peer for its own sessions. A plugin sends a `tool_call` with `"_meta": {"paihuo": {"waiting": {"reason": "...", "message": "..."}}}`. It needs a `message`, and it counts until this tool call is `completed` or `failed`, or the turn ends. If several count, the newest is shown.

What does not change:

- A question that the caller can answer ends the turn: `activity` is `waiting_for_input`, `attention` is `input-required` if an A2A agent asks, and `/send` is the answer.
- A session of Vibe Island keeps the `activity` and the `attention` of its CLI and has no `waiting`. So an `attention` without `waiting` that is not `input-required` still means: go to Vibe Island.
- The router answers `session/request_permission` at once, by the `permission` in the config. So `acp:` and `cli:` targets are never `waiting_approval`, and A2A clients of the router never see it. An A2A agent that says `auth-required` still fails its turn.
- An adapter that cannot wait for the person ends its turn with `RESULT: FAIL needs_approval: <message>`. This turn is over and has no `attention`.

### 9.2 Pull targets

A `pull:<name>` target is an agent that nobody can call, for example one in the cloud. It fetches its tasks from the router and brings back the answers. The config of the router names it, with a key of its own. Its `tier` is `standard`, its `sid`s begin with `pull-`, `/health` counts it under `pull`, and a plugin cannot have the name `pull`.

**For the caller** it is a target like any other, also behind a peer:

- `/start` puts the task into the inbox of the target and answers at once with the `sid`, whether the agent is there or not. `folder`, `model` and `effort` are `ignored`.
- `activity` is `queued` until the agent takes the task, then `processing`, and `done` after its answer. While it is `queued`, so is `status`, outside a batch too.
- One time limit (in the config; the reference: 3600 seconds) counts from `/start` or `/send`, as `duration_sec` does, so the time in the inbox is part of it. After it the turn is `failed`. `result` is `FAIL not taken after <n>s` if nobody took the task, which means that nothing was done; else it is `FAIL timeout after <n>s`, or as in Section 9.1 if the turn is `waiting_approval`.
- One inbox has at most `16` turns that are not over. For one more, `/start` and `/send` are `429`.
- `/send` is `400`, unless the config says `resume` for this target. Then it puts another task with the same `sid` into the inbox, or is `409` while a turn is not over.
- `/stop` ends the turn at once. A task that was not taken MUST NOT be handed out any more. An agent that has the task learns of the stop at its next call; `note` says that it may work on until then.
- When the router restarts, every turn that is not over becomes `failed`, as with other targets. That includes tasks in the inbox.

**For the agent** there are four routes. The key of an inbox MUST open only the routes below `/pull/`; on any other route that needs a key it is `401`. The main key is `401` below `/pull/`. No two inboxes have the same key: it says which inbox is meant, so no request names one.

| Route | Body | Answer |
| --- | --- | --- |
| `GET /pull/check` | | `{"pending": <number of tasks that nobody has taken>}` |
| `POST /pull/take` | `{}` | `{"lease", "lease_sec", "sid", "text", "artifacts"}`, or `{"lease": null}` if there is no task |
| `POST /pull/progress` | `{"lease", "waiting"?}` | `{"lease_sec"}` |
| `POST /pull/ack` | `{"lease", "text"}` | `{}` |

A missing field, or one of a wrong form, is `400` and changes nothing.

- **`check`** MUST answer at once and change nothing. A script can ask every few seconds and wake its agent only if `pending` is not `0`, so an empty inbox costs no model call.
- **`take`** hands out the oldest task. A task MUST be handed out only once. Two calls at the same time never get the same one, and it does not come back into the inbox when its lease has run out: the agent may have done half of it, and Section 5 leaves it to the caller to repeat such a task.
- **`lease`** is the name of this one hand-out, and `lease_sec` how long it lasts from now (in the config; the reference: 300), never more than what is left of the time limit. Every accepted call with it begins that time anew. If it runs out, the turn is `failed` with the `result` `FAIL lease ran out after <n>s`. While the turn is `waiting_approval`, the lease does not run out; only the time limit counts.
- **`progress`** says that the agent is still at work. With `waiting`, in the form of Section 9.1, the turn is `waiting_approval`; without it, it is `processing` again.
- **`ack`** ends the turn. `text`, which is not empty, is the whole output, and Section 3 finds the conclusion in it. An agent that has failed writes `RESULT: FAIL <reason>`.
- **Too late:** With a `lease` that is unknown, belongs to another inbox or has run out, or whose turn has ended, every call MUST be `410` and change nothing. The answer is not kept, and the agent should stop working on the task. One exception, in case the answer got lost: once an `ack` was accepted, every further `ack` with this `lease` is `200` and changes nothing. After a restart of the router it may be `410`, although the first `text` was kept.

### 9.3 Artifacts

An artifact is a file that the router keeps: `{"id", "name", "size", "sha256"}`. The `id` is random. `name` has `1..100` characters, no `/`, `\`, line break or other control character, and is not `.` or `..`. `size` is in bytes, `sha256` in lower-case hex. Nothing in it tells where the file is on the machine.

- **`POST /artifacts?name=<name>`** takes the bytes of one file as its body, with any `Content-Type`, and answers with the artifact. A wrong `name` is `400`.
- **`GET /artifacts/<id>`** answers with exactly these bytes, or `404`. Whatever the file is, the answer MUST have `Content-Type: application/octet-stream`, `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`, so that a browser never runs an HTML file from here.
- **Who may fetch:** whoever has the main key, as on every route. There is no token, and no link that works without the key.
- **Results:** `/show` has `artifacts`, a list of the files of the latest turn: `[]` if there are none, and missing while the turn runs and for Vibe Island. It takes the place of `files` and is always next to `stdout` or `result`, outside the 6000 characters of Section 3. The lists do not have it. The files come from pull targets, from `gemini:web` and from plugins with `files: true`, whose messages stay as they are. For a plugin, the name of the file in the `uri` counts; the router replaces characters that a `name` cannot have, and shortens one that is too long but keeps its ending. The router keeps a copy: what a plugin does to its file later has no effect.
- **Collecting a batch:** With the new parameter `collect` *(boolean, like `attention`, also in a batch with `wait: true`)*, `/wait` adds two fields for every session or task that is over: `artifacts`, and `output`, the output of that turn as far as the router keeps it (Section 3), a failed turn included. For the `run` of a batch, this answer is the list of what came: who has delivered (`output`), and who has failed and why (`status`, `result`). The client fetches the files one by one; there is no archive.
  - `output` is an artifact with the name `<sid>.md`, without `<node>/`. It is `null` if there was no output or no session, and `{"error": "<reason>"}` if the router cannot tell or cannot hand it over, such as for Vibe Island and for a peer that does not know this section or does not answer.
  - Like any artifact, it can be the input of another task, such as one that sums up the batch.
  - In a batch, both fields belong to the turn of the batch, like the rest of the row, and stay after another `/send`.
- **Input:** `/start` and `/send` take `artifacts`, an array of `id`s; a batch takes it like `text`, for each task or for all. The target gets copies.
  - A target that takes files has `"artifacts": true` in `/targets`: pull targets, plugins with `"artifacts": true` in the manifest, a field that the Python version ignores, and ACP and CLI targets with `"artifacts": true` in the config. For any other target, and for an unknown `id`, the answer MUST be `400`, and nothing was started; in a batch, only this task is `failed`. `ignored` never names `artifacts`.
  - A pull agent fetches the files itself. For the others, the router puts them into a folder on the machine of the target. All of them arrive: it changes a name that is there already, ignoring case, and one that is too long for the disk.
  - A plugin gets them as data: in `session/prompt`, one `resource_link` for each file follows the text, with the `name` of the artifact and the `uri` of the copy. It takes files only from there, since a path in the text can come from anybody. For ACP and CLI targets, the router adds a line `Files:` to the text and then the path of each file on its own line, all before the sentence of `report`.
- **For a pull agent**, `take` lists the files of the task in `artifacts`, `[]` if there are none. `GET /pull/artifacts/<id>?lease=<lease>` fetches one of them; any other `id` is `404`. `POST /pull/artifacts?lease=<lease>&name=<name>` hands back a file. It then belongs to the turn, so `ack` does not name it. The same `name` with the same content once more, in case the answer got lost, gives the same artifact and does not count again. For `lease`, Section 9.2 holds; it does not run out while a file is on its way.
- **Limits:** The input of a turn has at most `32` files, as many as a batch has tasks, and 50,000,000 bytes in all. The same goes for the files that it hands back; `output` does not count. An upload is `413` if the file alone is larger, or if a pull agent goes over a limit with it. `/start` and `/send` over a limit are `400`. In a batch, too many `id`s are a wrong form, so nothing is started; with too many bytes, only this task is `failed`. A file of a plugin or of `gemini:web` over a limit is left out, and the last line of the output says so, such as `[2 files left out]`.
- **How long:** The reference deletes a file, `output` included, 30 days (in the config) after a task last got it or handed it back, or earlier, together with the logs of the last session that has it. A file that no task has used goes 24 hours after its upload. After that it is `404`, even if an answer still names it.
- **Several machines:** The `id` of a peer's artifact begins with `<node>/`, like its `sid`s, and `GET /artifacts/<node>/<id>` fetches it through this router. `/start` and `/send` take the `id`s of this router and of its peers for a target on any machine: the router first carries the file there and checks its `sha256`. If that fails or takes more than 90 seconds, the answer is `502` with an `error` that begins with `file not carried: `, whatever the peer answered, and nothing was started; only an unknown `id` is `400`, as above. A peer that does not know this section takes no files, so that is this `502` too. It also ignores `attention`: for its sessions, a wait can last until its timeout.

### 9.4 Rules above that change

| Section | Change |
| --- | --- |
| 1, Auth | There are more keys than one: each inbox has its own, and below `/pull/` the main key is not the right one |
| 1, Content type | The answer to a `GET` of an artifact is the file, not JSON |
| 1, Request body | The body of an upload is the file, up to 50,000,000 bytes, and a larger one is `413` |
| 2 | The routes of `/pull/` and `/artifacts` have no MCP tool. `wait` also takes `attention` and `collect`; `start` and `send` also take `artifacts` |
| 2.1 | A row may have `artifacts` |
| 2.2 | An unknown `pull:` target is `400` too, and so are `artifacts` that the target cannot take. A batch with `wait: true` also takes `attention` and `collect` |
| 2.3, `activity` | `waiting_approval` is new, and `queued` is no longer only for batches; both are not over. The same goes for the `status` `queued` |
| 2.3, `attention` | `approval-required` is new. Any other value but `input-required` is still for Vibe Island. During a turn, it ends a wait if the caller asks for that, and the row of a batch has it too |
| 2.3, rows | With `collect=true` they have `artifacts` and `output` |
| 2.4 | `artifacts` takes the place of `files`; no path is shown any more |
| 3, rule 1 | The output of a turn of a batch, and one that was handed out as an artifact, is kept after another `/send` too |
| 3, rule 2 | `/sessions` and `/pending` also show `waiting`, which has words of the agent |
| 3, rule 4 | `artifacts` is outside the cap |
| 4 | `/health` also counts `pull`; the check `health-counts` has to learn this kind |
| 5 | The `502` `file not carried: ...` is new; for it, the status that the peer gave is not passed on |
| 6, plugins | `_meta.paihuo.waiting` in a `tool_call`, `"artifacts": true` in the manifest and then `resource_link`s in `session/prompt`, and `pull` as a reserved name |
| 6.1 | `gemini:web` hands back `artifacts` in the place of `files`, and a bridge can be `waiting_approval` |
| 7 | `404` is sure for `pull-` too. `410` also means a `lease` that is over, `413` a file that is too large, and `429` a full inbox. `502` also means that a file could not be carried to a peer |
