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
- **Content type:** Every answer to `GET`, `POST` and `DELETE` that has a body MUST be `application/json` (UTF-8). The only exception is `GET /events` (Section 2.6), which returns `text/event-stream; charset=utf-8`.
- **Request body:** One JSON object, else `400`. `/mcp` also takes a JSON array of messages and answers with an array; an empty one is `400`. The `Content-Type` of a request is checked only below `/a2a/`. A body of 1,000,000 bytes and chunked transfer MUST be accepted. A larger body is `413` on `/mcp` and `/a2a/`, and `400` on all other routes.
- **Errors:** A refused request has a status of `400` or more and MUST carry `{"error": "<text>"}`, sometimes with details next to it (`stderr`, `node`). For `400`, `403` and `413`, `/mcp` gives a JSON-RPC error with `id: null` instead, and so does `/a2a/` for `413`.
- **MCP endpoint:** `POST /mcp` (also `/mcp/`) speaking Streamable HTTP JSON-RPC 2.0.
  - It is stateless: there is no session id, and `initialize` MAY be left out. The answer is always one JSON body, never SSE. A notification gets `202` without a body.
  - Supported `MCP-Protocol-Version` values: `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`. An omitted header is accepted, any other value is `400`. `initialize` ignores the header; it answers with the `protocolVersion` that the client asked for if it is one of the four, else with `2025-11-25`.
  - `GET /mcp` returns `405` (`Allow: POST, DELETE`); `DELETE /mcp` returns `204`.
  - When an `Origin` header is present, only `http(s)://localhost|127.0.0.1|[::1]` (any port) or `https://<Host>` (as in the `Host` header of the request) is accepted; all others return `403`. `GET /events` (Section 2.6) enforces the same `Origin` check; other routes do not look at `Origin`; the key protects them.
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

For 1:1 parity with HTTP routes, the MCP server exposes 14 additional management/bridge tools (18 total). Each has a route of the same name and takes the same fields (`?` = optional):

- `GET`, with the fields in the query: `sessions`, `pending`, `health`; from Vibe Island only: `usage`, `earlier` (`limit?`), `find` (`q`, `timeout?`), `tasks` (`pending?`), `inbox` (`limit?`).
- `POST`, with the fields in a JSON body: `send` (`sid`, `text`, for Vibe Island sessions `steer?`, and for plugins that take them `model?` and `effort?`), `stop`, `archive` (`sid`); for CLI sessions only: `open` (`sid`); for Vibe Island sessions only: `resume`, `restart` (`sid`).

Tools for `GET` routes MUST have `readOnlyHint: true`, the others `readOnlyHint: false` and `destructiveHint: true`.

**Form of a value**, in a body, in a query and in the arguments of a tool:

- **Boolean:** `true`, `1`, `"1"`, `"true"` and `"yes"` are true; `false`, `0`, `"0"`, `"false"` and `"no"` are false. Case and spaces around it do not count. `summary`, and in a batch `report` and `wait`, MUST be one of these, else `400`. For one task, any other string or integer in `report` is false; in `steer` and `pending`, everything else is.
- **Integer:** Also as a string of digits.
- **Characters** are Unicode code points in all limits, not bytes or UTF-16 units.
- **`sid`:** Its first characters MUST do as well if they are at least `6`, without `<node>/`, and fit exactly one session, archived ones included. If they fit none it is `404`, if several `409`. Answers have the full `sid`; only with `sids`, the row of a session of a peer or of Vibe Island has what was asked for. For Vibe Island only `wait` does this, with `404` in both cases; else its CLI decides.

**Form of an answer.** Over HTTP, `/targets`, `/sessions`, `/pending` and `/show` (without `extract`) answer `{"exit_code", "stdout", "stderr", ...}`, where `stdout` MUST hold a JSON object as text. `exit_code` is that of the router or of the Vibe Island CLI, never that of the agent (`process_exit_code`). `/send`, `/stop`, `/archive` and `/open` answer in the same form, with an empty `stdout` unless the session is one of Vibe Island; next to it `/send` has the `sid` and, but for Vibe Island, `ignored` as `start` has it (Section 2.2), and `/stop` and `/archive` may have a `note` (Section 6). For `/open`, `exit_code` is that of the command it runs (Section 6). What the Vibe Island CLI answers is passed on with `200` even if the command failed (but for `/wait` and timeouts, see Section 7): a client MUST look at `exit_code` too, and finds the reason in `stderr`.

For `/sessions` and `/pending`, `stdout` holds `{"sessions": [{"sid", "activity", "attention", "result", "preview": {"user"}, "target", "mine", "duration_sec", "process_exit_code", ...}]}`. `preview` MUST hold nothing but `user`. `attention` is empty or `null` if no action is needed; `/pending` has only the rows where it is not. `mine` says whether this router started the session. The newest session comes first; those of peers follow after all others, and have `node` and `run` too.

Over MCP, `tools/call` MUST return one `content` item of type `text` that holds a JSON object. It has the fields of the HTTP answer; except for `start`, `send` and `stop`, a JSON object in `stdout` takes the place of `exit_code` and `stdout`. `isError: true` means that the call was refused or failed, with the reason in `error` or `stderr`. A turn that failed or is still running is not an error, and neither is a batch in which tasks failed. JSON-RPC errors are for the protocol only: `-32601` for an unknown method, `-32602` for an unknown tool or for `arguments` that are not an object.

### 2.1 `targets`

Returns `{"targets": [{"id", "tier", ...}], "folders": [...]}`. `id` is what `start` takes. `tier` MUST be in every row and is `"standard"` or `"experimental"`. Only plugins that say so in their manifest are experimental (Section 6.1). The row of a plugin may have `models` and `efforts`, the values that it offers for these two fields of `start`, both as lists of `{"id", "label"?}`.

The targets of this machine come first, the standard ones before the experimental ones. Those of configured peer nodes follow; they have a `node` field too. They keep the `tier` that the peer gives; if a peer gives none of the two, it is inferred from the ID.

The call MUST NOT fail solely because an optional bridge (such as Vibe Island) is missing, closed or broken. Degradation is reported inline, next to `stdout`: `island` and `hint` (values in Section 4), `nodes` and `plugins` as `{"<name>": "ok" | "<reason>"}`. One exception: if the Vibe Island app is open but does not answer for 60 seconds, the call is `504`.

### 2.2 `start`

**One task.** Request body (JSON):

- `target` *(string, required)*: Target ID from `targets` (e.g. `cli:codex`, `acp:mock`, `a2a:echo`, `<plugin>:<target>`, `<node>/<target>`, or a Vibe Island ID without a prefix).
- `text` *(string, required)*: Self-contained task prompt.
- `folder` *(string, optional)*: Working directory (`/` absolute or `~`-prefixed) on the machine of the target, for ACP and CLI targets and plugins that declare it. `400` if relative, or if allowed but missing; `403` if outside the allowed roots (`PAIHUO_FOLDERS`; by default the home directory without its hidden folders and `Library`), whether it exists or not. The router's workspace and what is below it are always allowed. The router's own folder, the folders in it except its workspace, and those above it are never allowed, not even through a link or another spelling of the path (capital letters where the file system ignores them). Vibe Island gets the value unchecked. Without `folder` the task runs in a workspace of the router.
- `model` *(string, optional)*: Passed only to targets that accept it (e.g. Vibe Island, plugins declaring `model`).
- `effort` *(string, optional)*: Passed only to targets that accept it.
- `run` *(string, optional)*: Label recorded locally to group multiple sessions for `wait(run=...)`.
- `report` *(boolean, optional)*: When `true`, appends an instruction requesting a trailing `RESULT: <one-line conclusion>` or `RESULT: FAIL <reason>` line.

An optional field that is `null` counts as left out. A field of another type and an empty `text` MUST be `400`. Leave an optional field out rather than send an empty string: in `folder`, `model`, `effort` and `run` the reference refuses that with `400`.

Response includes:

- `sid` *(string)*: Unique session identifier (`<node>/<sid>` for peer targets).
- `ignored` *(array of strings, optional)*: Those of `folder`, `model` and `effort` that the caller supplied and the target does not support. Unknown fields are dropped silently.
- `run` and `node` *(string, optional)*: The label, and the peer that runs the task.

An unknown `acp:`, `cli:` or `a2a:` target, or one of an enabled plugin or a configured peer, MUST be `400`. Any other name is passed to Vibe Island; if that fails, the answer is `200` with a non-zero `exit_code` and no `sid`.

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

In the response for a batch, `max_concurrent` and, in every row, `id`, `target`, `status` and `result` are always there; `summary=false` leaves out only `counts` and `summary`. `sid` is `null` if no session was started; if one was, the row also has `ignored`, as in Section 2.2. A row does not change any more once its task is over, not even after another `/send` or an `/open`: ask for a later turn with `sid` or `sids`. The one exception is a conclusion that did not come, see the end of this section.

With `sids`, with `summary` and in a batch, trouble with one session MUST NOT hide the others: the answer is `200`, and the row tells of it. With `sids` and for the `run` of single tasks:

- What this router finds itself is over at once, even if the session goes on. `activity` is `missing` for an unknown `sid`, and `failed` for an ambiguous one, for a peer that is gone and, if Vibe Island is not installed, for one that only it may know. `result` is `FAIL <error>`.
- A `sid` that its peer or Vibe Island does not know is `missing` too, but without an `error`, and `result` is `""`. For one of Vibe Island this takes 15 seconds in which it answers, with the `activity` `null` until then.
- After any other error of a peer (no answer, a refused key, an ambiguous `sid`), and while Vibe Island is closed, fails or does not answer, `activity` is `null` and `result` is `""`. The row MUST NOT be over: the session may go on, so the peer or Vibe Island is asked again until the timeout.

Without `summary`, a `run` of single tasks differs in two points: a peer that is gone is not over either, and a Vibe Island that fails makes the whole call fail (`502`, `504`).

In a batch, any error ends the task, with `FAIL <error>` as its `result`. But some may pass, and end it only if there was no good answer for 30 seconds: a peer that gives no answer or a `5xx`, and a Vibe Island that is closed, fails or does not answer.

**A conclusion that did not come.** With `summary` and in a batch, the router asks a peer or Vibe Island for the conclusion when the turn is over. If it does not get it (no answer, an error, or an answer that cannot be read, also if that happens between a peer and its own Vibe Island), the row MUST NOT be `ok`, because the conclusion may be a `FAIL`:

- The router asks again for a short time first, unless the error is one that stays, such as a `404`. In the reference that is 10 seconds, and one slow answer may take all of them. In a batch the task is still `running` until then. With `sids` and for the `run` of single tasks, the answer to `wait` may come so much after the timeout, and 3 seconds more if the peer was already slow to say that the turn is over. If Vibe Island does not answer at all, it may even be a minute or more, because each question to it is given up only after 60 seconds.
- Then the row is over, with the `activity` that the peer or Vibe Island has told. It has an `error`, so its `status` is `failed`, but `result` is `""`, not `FAIL ...`. The `error` says that the turn is over, that its conclusion could not be fetched, and how to get it. Nothing says that the task has failed: do not dispatch it again because of this.
- Every later `wait` MUST ask for it again, also one for the `run` of a batch. That one keeps its timeout: what comes later is in the answer to the next.
- A peer and Vibe Island know only the conclusion of the latest turn. So if another `/send` has gone into the session before the conclusion came, the row MUST NOT have what they say then: it stays `failed`, and the `error` says that another message has gone into the session. That also goes for a `/send` whose answer was lost, but not for one that was refused. In a batch, every `/send` since the start of the task counts, and this is for good, because the row is about that task. Only one with `steer` into a turn of Vibe Island that is not over does not count: the turn goes on with it, and its conclusion is that of the task. With `sids` and for the `run` of single tasks, the next `wait` tells of the latest turn.
- If a `/send` goes into a session while the router asks whether its turn is over, the answer may be from before that message. So the router does not take it for the end of a turn, but asks again. With `sids` and for the `run` of single tasks, `activity` is `null` until then. If the session of a batch runs then, that is the next turn.
- A router knows only the messages that go through it. If somebody sends one on the other machine itself or in Vibe Island, it notices that only if the session of a batch runs again when it asks once more. If that later turn is over by then, the row may have its conclusion. The same goes for a message with `steer` if the turn had just ended and the router had not seen that yet; in the reference it looks every 3 seconds.

### 2.4 `show`

Parameters:

- `sid` *(string, required)*
- `extract` *(string, optional)*: Set to `"result"` to return only the conclusion line; any other value is `400`.
- `limit` *(integer, optional)*: Page size (`0` returns no items). By default `20`, but for a Vibe Island session without `offset` all that its CLI gives.
- `offset` *(integer, optional)*: How many of the newest items to skip.

`stdout` holds `{"sid", "markdown", "items": [{"text"}, ...]}`: the output of the latest turn, one item for each line, oldest first within the page. `markdown` is the whole output and is not paged. What Vibe Island puts in its items is up to it.

With `extract=result` the response has `found` *(boolean)* and `result` *(string, empty if not found)* instead. If `exit_code` is not `0`, Vibe Island has failed or its answer could not be read: then `found: false` does not mean that there is no conclusion.

Response includes `duration_sec`, `process_exit_code` and optional `attention`. If a plugin has handed back files in the latest turn, `files` lists their absolute paths on the machine of the session (the reference keeps them in `logs/files/<sid>/`). It is in the JSON object in `stdout`, or next to `result` with `extract=result`.

### 2.5 `transcript`

**New in the TypeScript version** ([ts/](ts/README.md)). `paihuo.py` answers `404`, there is no MCP tool yet, and a router without it conforms.

`POST /transcript` writes the original text of **one** conversation into a file and tells where it is. It is no `GET` because it writes, and because the address of a request may end up in a log: there the id of a conversation has no place.

Request body (JSON), one of the two:

- `sid` *(string)*: A session of this router, also an archived one.
- `target` and `native_id` *(strings)*: A conversation by its id in the program that keeps it, also one that this router has not started. Only for `cli:` targets whose command is Claude Code or Codex.

Response:

- `path` *(string)*: The file, on the machine of the router. `bytes` *(integer)* is its size, `id` *(string)* its name without the ending, and `target` the target.
- `coverage` *(string)* and `reason` *(string | null)*: `full` MUST mean that every message of the user and of the assistant is there, whole, and only then `reason` is `null`. `partial` means that something is missing, and `latest-turn` that there is only what the router itself has of the latest turn.
- `turn_count` *(integer)* and `fingerprint` *(string)*: How many turns there are, and their SHA-256, see below.
- `reused` *(boolean)*: Whether it is the file of an earlier request. As long as the size and the time of the source stay the same, the source is not read again. If they have changed, but not what the file would say, the earlier file counts, too.

Rules:

- The answer MUST NOT hold the text.
- Only the conversation that was named is opened, and only for reading. No agent gets a message, and no model is called.
- An answer may take some seconds. Then only others that want a transcript have to wait.

**The file** is `handoffs/<id>.raw.json`, open to its owner only. Each turn is on a line of its own.

```json
{
  "id": "ho_...",
  "source": {"target": "cli:claude", "kind": "cli", "sid": null, "native_id": "...", "url": null, "node": null, "path": "..."},
  "coverage": "full",
  "reason": null,
  "extracted_at": "2026-12-26T07:00:00Z",
  "fingerprint": "...",
  "turn_count": 2,
  "turns": [
    {"role":"user","at":"2026-12-26T06:58:12Z","text":"..."},
    {"role":"assistant","at":"2026-12-26T06:58:20Z","text":"...","parts":[{"type":"tool_call","call_id":"...","name":"Read","input":"{...}"},{"type":"tool_result","call_id":"...","text":"..."},{"type":"text"}]}
  ],
  "files": []
}
```

- `turns`: One for each message, oldest first. `role` is `user` or `assistant`, and `text` what the message says. `at` is missing if nobody knows the time. `text` is `""` if the assistant has done something without a word, or if the user has sent only a picture.
- `parts`: What else belongs to a turn, in its order. An item with the `type` `text` and nothing else stands for the `text` of the turn. The others are `thinking` (`text`), `tool_call` (`name`, `input` as text, `call_id`), `tool_result` (`text`, `call_id`, and `is_error` if it failed), `interrupted` by the user, `error` in the place of an answer, and `image`, `document` or `audio` for a file that is not in here.
- `with_user: true` in such an item: Not all that the two say to each other is a message. A question or a plan that the assistant puts to the user is a `tool_call`, and his answer, or his reason for refusing a call, is the `tool_result`. Both have this mark if the router knows the tool. Whoever reads only `text` misses them.
- `fingerprint`: SHA-256 of `turns` as JSON in UTF-8 without spaces and without `\u` escapes for what is not ASCII. The same turns have the same one.
- `files`: What a plugin has handed back in the latest turn, as for `/show`.
- `source.path`: What was read.
- A file has at most 50 MB. Then the oldest `parts` are left out first, and after them the oldest turns.
- What stands next to a conversation MUST NOT be in it: accounts, requests, costs, system prompts, and the settings of the user.

**Clean-up:** If a conversation has changed, there is a new file. The last three of it stay, and all with the coverage `latest-turn`: the log of an earlier turn is gone. A file that somebody has changed is written anew when it is asked for again. The files go together with their session (`PAIHUO_KEEP_DAYS`); one without a session goes when nobody has asked for it for the same time. `/archive` leaves them.

**Errors:** `400` for a field of another type, neither or both of the two, an unknown `cli:` target, a target that cannot be asked by `native_id`, and a `native_id` that is no UUID. `404` for a `sid` or a conversation that is not there, `409` for a short `sid` that fits several. `502` for a conversation that is there and cannot be read, with the reason. If a session is asked for by its `sid` and the program does not have its conversation, or it cannot be read, that is no error: then the answer is `latest-turn`. `501` for other machines, Vibe Island and other targets that the router cannot read yet.

---

### 2.6 Control-Plane Gate & Event Stream (`pause`, `unpause`, `events`)

For lightweight local control planes (menu-bar apps, status widgets) without polling:

- `POST /pause` (Bearer): Sets the **in-memory** dispatch gate. Body may be empty or `{}` (defaults to `paused: true`), or `{"paused": true|false}`. Invalid non-boolean `paused` returns `400`. Returns `200 {"paused": <bool>}`. Because the gate lives in memory only, restarting `paihuo` clears it (`paused: false`).
- `POST /unpause` (Bearer): Clears the dispatch gate (`200 {"paused": false}`). Note: distinct from `POST /resume`, which reopens an individual session.
- While paused:
  - New `POST /start` requests (single task and batch fan-out, over HTTP or MCP) return `503 {"error": "dispatch paused", "code": "dispatch_paused"}`.
  - New A2A sessions via `POST /a2a/<target>/` (`SendMessage` / `message/send`) are rejected with JSON-RPC error `-32603` (`dispatch paused`), while follow-up messages on existing continuable A2A conversations remain allowed.
  - Queued tasks in an already-accepted batch wait while paused without consuming their slot-wait time budget (`FANOUT_SLOT_WAIT_SEC` or task timeout), and resume automatically after `/unpause` (or fail if the batch is cancelled or `paihuo` is stopping).
  - Running turns, `POST /stop`, `POST /send`, `POST /archive`, and all read routes remain available.
- `GET /events` (Bearer; enforces the same local-loopback / same-origin HTTPS `Origin` check as `/mcp`, returning `403` on disallowed origins): Returns `text/event-stream; charset=utf-8` emitting `event: status` frames carrying only lightweight counts and gate state:
  `{"seq", "reason", "paused", "running", "attention", "failed", "ts"}`.
  It never streams raw logs, prompts, or secrets. Idle connections send `: keepalive` comments (default every 20s). Pass `?once=1` to receive only the initial `snapshot` frame and close.

### 2.7 Read-only history & stats (`history`, `stats`)

Read-only views over `registry.json` and log sizes on this machine. They MUST NOT include prompts, full transcripts, or secrets. Conclusion text is omitted; character counts are included.

- `GET /history` (Bearer): Recent local dispatch rows, newest first.
  - Query: `limit` *(integer, optional)* defaults to **`20`**, minimum `1`, maximum **`100`**. Invalid values return `400`.
  - Optional filters: `since` and `until` as UTC timestamps like `2026-01-01T12:00:00Z` (invalid values return `400`; `since` after `until` returns `400`). `target` filters to one target id (empty `target` is `400`).
  - Answer `200`: `{"total": <int>, "history": [<row>, ...]}`. Each row has `target`, `status` (`ok` / `failed` / `running` only; `queued` counts as `running`), `activity`, `duration_sec`, `exit_code` (`process_exit_code`), `raw_output_chars` (Unicode code points in the first **2 000 000** bytes of `logs/<sid>.md`, UTF-8 decoded; Python and TypeScript use the same cap), `conclusion_chars`, `sid`, and optional `run`, `at`. Rows are local dispatches on this machine: sessions with a `node` field are omitted; entries with listed `kind` or matching `cli:` / `acp:` / `a2a:` / `grokbot:` / `gemini:` / `doubao:` target prefix are included (plugin rows with `kind` `acp` included; missing `kind` matched by prefix).
- `GET /stats` (Bearer): Aggregate over the same local rows (same optional `since`, `until`, `target`).
  - Answer `200`: top-level `count`, `finished`, `ok`, `failed`, `success_rate` (among finished rows), `raw_output_chars`, `conclusion_chars`, `compression_ratio` (`raw_output_chars / conclusion_chars`, or `null` when there is no conclusion text), `duration_sec` `{min, max, mean, p50, p90}`, echo of filters when given, and `targets` map of the same fields per target id.

CLI: `paihuo history --json` and `paihuo stats --json` call these routes (`history` accepts `-n` for `limit` and the same filters).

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
4. **Payload cap:** Except in `/sessions`, `/pending` and `/targets`, which are never truncated, `stdout` MUST hold at most `6000` characters (`MAX_CHARS`); `result` and the rows of `wait` are outside this cap, but in such a row `error`, `stderr` and a long `attention` have at most as many characters each. For `/show`, implementations first drop `markdown` (`markdown_truncated: true`) and then drop oldest items (`truncated: true`) while guaranteeing valid JSON. Other Vibe Island output is cut off (`truncated: true`) and may then not parse.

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
  "island": "ok",
  "paused": false
}
```

The counts are numbers of targets; `nodes` is the number of configured peers, whether they answer or not. A kind that a router does not have may be missing.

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

- **Plugins (`<plugin>:<target>`):** Out-of-process stdio JSON-RPC implementing a small subset of ACP v1 (`initialize`, `session/new`, `session/prompt`, `session/update`, `session/cancel`, `session/request_permission`, optionally `session/resume` or `session/load`). A plugin with `files: true` can hand back files as `resource_link`; one with `tier: "experimental"` is an experimental target (Section 6.1). Full manifest and message contract: [docs/plugins.md](docs/plugins.md).
- **ACP targets and plugins after the end of a session:** A session that has been idle for some time (reference: 15 minutes) ends by itself: its `waiting_for_input` becomes `done`. An agent that reports `sessionCapabilities.resume` or `loadSession: true` in its answer to `initialize` keeps its conversations. `/send` to an ended session then starts the agent again, opens the conversation with `session/resume` or `session/load`, and keeps the `sid`; this may take up to 75 seconds. Without either capability, or if the agent has lost the conversation, the answer is `410`. After a `502` `/send` can be tried again.
- **CLI targets after the end of a turn:** With `resume` in its config, a target accepts `/send`, which runs the command again in the same conversation. Without it, `/send` is always `400`.
- **Going on in the app of the agent (`/open`):** With `resume` and `open` in its config, a CLI target accepts `/open` while no turn runs. The router then runs the command in `open`, on the machine of the session: it shows the conversation in the desktop app of the agent. The router never does this by itself.
  - The command runs in the folder of the session, with a terminal as its stdin, stdout and stderr: it may refuse to work without one. A program that still runs when the command has ended, such as the app, is neither waited for nor ended, and can write to that terminal as long as the router runs.
  - From then on the conversation belongs to the app, because the router does not see what happens there: `/send` MUST be `410`, also after a restart, and `/stop` has no `note`. `/wait` and `/show` keep the last turn, and `/open` can be called again.
  - `exit_code` `0` says only that the command worked. With any other one (`127` if it cannot start), `stderr` has the reason, or names the code if the command said nothing, and the session is as it was before. If the command takes too long (reference: 20 seconds), the router ends it and answers `504`; the app may have the conversation by then, so `/send` is `410`. The same goes for a command that still runs a moment after the router was told to stop (reference: 2 seconds).
  - Refusals, in which case nothing is opened: `400` for a session of any other kind and for a target without `open`, `409` during a turn, and `410` for an archived session and one without a conversation. While the command runs, `/send` and another `/open` are `409`. For a peer without this route it is `404` with `node has no /open: update paihuo there`.
- **End of a session:** `/stop` ends the turn and returns a `note` when the conversation stays. `/archive` ends it for good: the session leaves `/sessions`, `/send` is refused, and `/show` still works. Its `note` says that a command from before a restart could not be ended.
- **A2A Server (`/a2a/<target>/`):** Exposes ACP and CLI targets over A2A 1.0 (`SendMessage`, `GetTask`, `CancelTask`, `ListTasks`) and 0.3 (`message/send`, `tasks/get`, `tasks/cancel`). There is no streaming and no push.
  - `SendMessage` answers when the task is over, unless the configuration has `returnImmediately: true` (0.3: `blocking: false`). The `sid` is in `metadata.paihuo.sid`. The same `contextId` continues the conversation. If its session cannot go on, as after `/archive` or `/open`, a new one MUST start, and `metadata.paihuo.note` says so.
  - Errors are JSON-RPC errors with HTTP `200`; only `401`, `404` and `413` are HTTP errors.
- **A2A Client (`a2a:<name>`):** Dispatches to external A2A JSON-RPC agents over HTTP(S), with an optional Bearer token loaded from `token_file` or `token_env` (never inline). Other machines need HTTPS unless `allow_http` is set.

### 6.1 Experimental Targets

**Plugins with `tier: "experimental"`** differ from other plugins only in their `tier`, their place in `/targets` and the switch below. `/health` counts them under `plugins`, and their state is in the field `plugins` of `/targets`.

**The switch `PAIHUO_EXPERIMENTAL`** counts for them: unset, empty, `1`, `true`, `yes`, `on` or `all` for all of them; `0`, `false`, `no`, `off` or `none` for none; or the names that are wanted, with commas between them. A name is the part of the target ID before the colon, such as `gemini`. Case does not count. Any other word in such a list is ignored, with one warning on `stderr`; if no name is left, none is on. A plugin that is switched off is not listed, `plugins` says `disabled by PAIHUO_EXPERIMENTAL` for it, and `/start` is `400`.

**`grokbot:desktop`, `gemini:web` and `doubao:desktop`** were built in once. They are plugins in [experimental/](experimental/README.md) of this repository now, and no part of this protocol. While such a plugin is not installed, `/start` is `400` with an `error` that says how to install it; the name is not passed to Vibe Island. Sessions from before that have the kind `grokbot`, `gemini` or `doubao`, and their `sid`s begin with it and `-`. They can be read, `/stop` and `/archive` work, and `/send` is `410`.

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
| `400` | Unknown target (see Section 2.2), invalid parameters, relative/missing `folder`, unsupported `/send` or `/open`, or `no second hop` |
| `401` | Missing or invalid Bearer key |
| `403` | Disallowed `folder`, or rejected `Origin` header on `/mcp` or `/events` |
| `404` | Unknown path, `run`, or `sid`, or the wrong method (`GET /start`). Only a `sid` that begins like one of the router's own (`acp-`, `cli-`, `a2a-`, or as in Section 6.1) is surely `404`; any other is looked up in Vibe Island, but for `/open`, where it is `400` |
| `405` | `GET /mcp`, `DELETE` on any other path, and `PUT` and `PATCH` on all |
| `409` | Turn or `/open` already in progress, a command or agent from before a restart still running, a session stopped while it was being reopened, a shortened `sid` that fits more than one session, or a new batch with a `run` that was used before |
| `410` | Session that is archived, was opened in the app of its agent, or cannot go on, removed ACP, plugin, or A2A target, or removed node |
| `413` | Body too large, on `/mcp` and `/a2a/` |
| `429` | Concurrency limit reached. `error` MUST contain `concurrency limit`: over MCP, nothing else tells. By default `4` live ACP and plugin sessions together, `4` CLI turns, `4` A2A turns, and `16` batches that are not over. An idle ACP session counts until `/stop` or its idle limit (Section 6), unless its last turn failed, it can be reopened, or it was started in a batch or over A2A |
| `500` | Unexpected error in the router |
| `502` | Start or reopening failed, Vibe Island failed during a wait (Section 2.3), peer unreachable/invalid response, or a conversation that cannot be read (Section 2.5) |
| `503` | The router is stopping, or dispatch is paused (`code: "dispatch_paused"`, Section 2.6) |
| `504` | Upstream timeout (Island 60s or peer node 90s; `/wait` on a peer, shortly after its own timeout), or the command of `/open` took too long |

---

## 8. Conformance Check

It has two parts: the first one is for every router, the second one for a router that is to take the place of the reference (Section 6.2).

**The first part**, [tests/conformance](tests/conformance), checks a running router against this document from outside, over HTTP and MCP. It needs only Python 3.9+, an address and a key file, so it also works for an implementation in another language; the folder can be copied.

```bash
python3 tests/conformance http://127.0.0.1:8977 --key-file ~/.paihuo/api-key.txt
```

- Every line names a check, its section here, what was expected, and what came. `--json` prints all of it as one line of JSON.
- By default no task is started. `--target <id>` adds the checks of `start` with one task and with a batch, `wait`, `show`, `send`, `stop`, `archive`, `open` (only that it is refused, so no app opens) and A2A: that target gets up to seven short messages, more only if the server breaks a rule, in sessions that are archived at the end. Name one that can do no harm, such as `acp:mock` with [examples/mock_acp.py](examples/mock_acp.py).
- `--queue` sends that target five more messages at the same time, to see whether a batch waits for a free slot.
- A check that needs something the server does not have, such as a peer, is reported as skipped, with the reason.
- Exit code: `0` if no check failed, `1` if one did, `2` for wrong usage or if no paihuo answers, or it stops answering (it gets the key only after a right answer to `GET /health`), `3` if none failed but the target did not take its first task or did not finish it within `--wait` seconds. The last line, or `error` with `--json`, then says why.
- It cannot see what does not show from outside: Section 6.2, how high the limits of Section 7 are, long timeouts, the messages to plugins and other agents (so not whether `report` arrives), an `/open` that works, and an unused field that is missing in `ignored`. It does not look at the order of `/sessions`, at a short `sid` that fits several sessions, at a peer or a Vibe Island that fails during a batch, or at a peer or a Vibe Island that does not hand over a conclusion. Some rules show only with a fitting target and are skipped otherwise: a turn of some seconds for `/stop`, `max_concurrent` and the timeout of a task, an answer that changes for `/send`, two `RESULT:` lines for the last one. How a long conclusion and a `FAIL` come into a row shows with a target that repeats its task, such as a `cli:` target with `/bin/echo`.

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

## 9. Planned: Waiting for a Person, Pull Targets, Artifacts, Readiness, Long Turns

**Not implemented.** The current version knows nothing of this section, and `tests/conformance` does not check it. The text comes before the code, so that routers, clients and adapters agree. The Python version will not get it; Sections 1 to 8 describe that one. For a version that has it, Section 9.9 names the rules above that change. All others stay as they are.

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
- The router answers `session/request_permission` at once, by the level of the session (Section 9.5). So `acp:` and `cli:` targets are never `waiting_approval`, and A2A clients of the router never see it. An A2A agent that says `auth-required` still fails its turn.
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
  - A target that takes files has `"artifacts": true` in its `capabilities` (Section 9.4): pull targets, plugins with `"artifacts": true` in the manifest, a field that the Python version ignores, and ACP and CLI targets with `"artifacts": true` in the config. For any other target, and for an unknown `id`, the answer MUST be `400`, and nothing was started; in a batch, only this task is `failed`. `ignored` never names `artifacts`.
  - A pull agent fetches the files itself. For the others, the router puts them into a folder on the machine of the target. All of them arrive: it changes a name that is there already, ignoring case, and one that is too long for the disk.
  - A plugin gets them as data: in `session/prompt`, one `resource_link` for each file follows the text, with the `name` of the artifact and the `uri` of the copy. It takes files only from there, since a path in the text can come from anybody. For ACP and CLI targets, the router adds a line `Files:` to the text and then the path of each file on its own line, all before the sentence of `report`.
- **For a pull agent**, `take` lists the files of the task in `artifacts`, `[]` if there are none. `GET /pull/artifacts/<id>?lease=<lease>` fetches one of them; any other `id` is `404`. `POST /pull/artifacts?lease=<lease>&name=<name>` hands back a file. It then belongs to the turn, so `ack` does not name it. The same `name` with the same content once more, in case the answer got lost, gives the same artifact and does not count again. For `lease`, Section 9.2 holds; it does not run out while a file is on its way.
- **Limits:** The input of a turn has at most `32` files, as many as a batch has tasks, and 50,000,000 bytes in all. The same goes for the files that it hands back; `output` does not count. An upload is `413` if the file alone is larger, or if a pull agent goes over a limit with it. `/start` and `/send` over a limit are `400`. In a batch, too many `id`s are a wrong form, so nothing is started; with too many bytes, only this task is `failed`. A file of a plugin or of `gemini:web` over a limit is left out, and the last line of the output says so, such as `[2 files left out]`.
- **How long:** The reference deletes a file, `output` included, 30 days (in the config) after a task last got it or handed it back, or earlier, together with the logs of the last session that has it. A file that no task has used goes 24 hours after its upload. After that it is `404`, even if an answer still names it.
- **Several machines:** The `id` of a peer's artifact begins with `<node>/`, like its `sid`s, and `GET /artifacts/<node>/<id>` fetches it through this router. `/start` and `/send` take the `id`s of this router and of its peers for a target on any machine: the router first carries the file there and checks its `sha256`. If that fails or takes more than 90 seconds, the answer is `502` with an `error` that begins with `file not carried: `, whatever the peer answered, and nothing was started; only an unknown `id` is `400`, as above. A peer that does not know this section takes no files, so that is this `502` too. It also ignores `attention`: for its sessions, a wait can last until its timeout.

### 9.4 What a target says about itself

The caller is mostly an agent that has to choose. For it, every row of `/targets` has `ready` and `capabilities`, and `description` if there is one. Here and up to Section 9.8, `"unknown"`, or `null` for any other kind of value, is a right answer: the router MUST give it for what it has not seen, and never guess.

**`ready`** is `"yes"`, `"no"` or `"unknown"`: whether the target could take a task now. Free slots do not count. With `"no"`, and after a check that went wrong, the row also has:

- `reason`: `not_installed`, `not_running` (its app is closed, and only the user can open it), `debug_port_missing` (its app is open, but so that the router cannot reach it), `needs_login` (also if the `check` of a CLI target ends with another code than `0`, or an ACP agent gives the error `-32000`), `needs_permission_mode` (its config leaves it no permission level, Section 9.5), `bad_config`, `gateway_offline` (nobody answers at its address), `probe_failed` (the look itself went wrong) or `other`. A client takes any other word as `other`.
- `next_step`: What the user can do, or else the words of the error, as one line of at most 300 characters. The router only says it: it MUST NOT close or restart an app that is open. If the words come from an agent or a plugin, they are treated like `message` in Section 9.1.

By default the router only looks, for 1 second at most. It starts nothing and does not call the agents on other machines, so it may find a `no`, but never says `yes`. With the new parameter `check` *(boolean, default `false`, any other value `400`)* it tries what can be tried without a task, all targets at the same time and without taking a slot. What takes more than 30 seconds is `unknown` with `probe_failed`. The tool keeps `readOnlyHint: true`: nobody gets a task from a check. But it starts agents, and some may keep an empty conversation.

| Target | By default | With `check=true` |
| --- | --- | --- |
| `cli:` | `no` if its command is not there | `yes` or `no` if its config has `check`: the arguments of a call that ends with `0` only if the agent is signed in |
| `acp:` | `no` if its command is not there | `no` if the agent cannot open a session, as for `/start`, else `unknown`: some say only at the first task that nobody is signed in |
| Plugins | `no` if its command is not there | What the plugin says, if its manifest has `"check": true` |
| `a2a:` | `unknown` | `no` if nobody answers, else `unknown`: only a task shows whether the token is right |
| Bridges (Section 6.1) | `no` if the app is open without its port | `yes` or `no` if the app is open and shows whether somebody is signed in; it is not opened for this |
| `pull:`, Vibe Island | `unknown` | `unknown` |

- **`/start` looks first**, in the same quick way. After a `no` it is `503`, with `reason`, `next_step` and an `error` that begins with `not ready: `, and nothing was started. In a batch only this task is `failed`, at once and without a slot, and its row has these fields. `unknown` is started like `yes`.
- **A mistake in a config file** no longer makes targets vanish without a word. An entry that has a `name` but cannot be used is in the list with `no`, unless another one with this name can be used. If the whole file cannot be read, `"config": {"<file>": "<reason>"}` next to `stdout` says so, as `plugins` does for a plugin without a readable manifest. `/health` still counts only what can be used.
- **A plugin with `"check": true`** in its manifest finds the same in `_meta.paihuo` of `session/new` when it is only asked. It MUST NOT open anything then, and answers with `"_meta": {"paihuo": {"ready": "yes"}}` next to its `sessionId` only if it has seen that a task could begin. Without that it is `unknown`, and after an error `no`. The `data` of an error can give the reason: `{"paihuo": {"reason": "needs_login", "next_step": "..."}}`. Other plugins are not asked.
- **If a target fails at a real start**, the `502` has `reason` and `next_step` too, and so has the row in a batch.

**`description`** tells the calling agent what the target is good for and what not. It comes from the config of the target or the manifest of the plugin, and is cut at 400 characters.

**`capabilities`** is an object with all of these fields. The router works them out from its code, the config and the last start of the agent; nobody writes them down a second time.

| Field | What it says |
| --- | --- |
| `permissions` | The levels that the target has, as an array (Section 9.5) |
| `folder`, `model`, `effort`, `artifacts` | Whether the target takes this field of `/start` |
| `files` | Whether it can hand back files (Section 9.3) |
| `send`, `native_id` | Whether `/send` can go on after a turn, and whether `/start` can take over a conversation (Section 9.7) |
| `approval` | Whether a turn can be `waiting_approval`. A plugin has to declare it: `"approval": true` in the manifest |
| `occupancy` | Whether the router can see that a conversation is open elsewhere (Section 9.7) |
| `concurrent` | How many turns or live sessions there can be at a time. Several targets may share this number (`429` in Section 7) |

### 9.5 Permission levels

`/start` takes `permission`, and a batch takes it like `model`:

- `text`: The agent answers in words and uses no tools.
- `readonly`: It may use tools to look things up, but changes nothing.
- `work`: It may do what its own settings allow. The router holds nothing back.

Rules:

- **Which levels a target has:** It has `text` or `readonly` only if more than a sentence in the prompt holds the agent to it. So `["work"]` alone means: nobody can hold this target to less.
  - CLI and ACP targets: `permissions` in the config is an object with the arguments for each level, `{"readonly": [...], "work": [...]}`, which take the place of `args`. Without it, an ACP target has the one level in `permission`, and a CLI target has `work`, whatever its `args` say.
  - Plugins: `permissions` in the manifest is an array. The `permission` in `plugins.json`, which is the user's, is the highest that counts; without the array it is the only one. The plugin finds the level of the session in `_meta.paihuo.permission`.
  - All others have only `work`.
- **Default:** `readonly` if the target has it, else the lowest level that it has. The answer to `/start`, and in a batch the row of a task with a `sid`, MUST have `permission`, the level that counts.
- A level that the target does not have MUST be `400`, and nothing was started; in a batch, only this task is `failed`. `ignored` never names `permission`.
- The level belongs to the session: `/send` keeps it, and is `400` if the config has taken it away since.
- A task over `/a2a/` can have `permission` in `metadata.paihuo`, next to `folder`, and finds the level that counts in the same place of the answer.
- What an ACP agent or a plugin asks for (Section 6.2) is allowed with `work`, and refused with the other two. That does not stop an agent that never asks: its arguments have to.
- **Using a tool never ends a turn.** A step beyond the level is refused, and the turn goes on. Only an adapter that cannot refuse a single step ends the turn: it is `failed`, and `result` names the step. With `work`, a question of the app is `waiting_approval` (Section 9.1).

### 9.6 Long turns

- **Limit:** `/start` with one task and `/send` take `task_timeout` too *(integer, `1..86400`)*, for this one turn. It takes the place of the limit in the config, so it can be longer than that, now in a batch too. `timeout` ends a turn only inside `tasks`, where it is another name for `task_timeout`; with one task, `ignored` names it.
- **If neither the call nor the config has a limit**, it is 1800 seconds, or 600 seconds after the last sign of life if that is later, but at most 7200 (all three: the reference). No turn ends because of silence before its limit, as those of ACP agents and plugins do now after 120 seconds. A pull target has its own limit (Section 9.2); Vibe Island has none, except in a batch, so for one task there `ignored` names `task_timeout`.
- **In a batch**, the machine that has the session ends the turn, so there is only one clock for it; the router of the batch does it only for Vibe Island and an older peer (Section 9.8). A turn that is `failed` with `FAIL timeout after <n>s` is `timed_out` there, with the words of Section 2.2, wherever its limit comes from. A task waits for a slot for 7200 seconds (the reference), or for its `task_timeout` if that is longer, and then it is `timed_out`.
- **During a turn** there are two more fields next to `duration_sec`, wherever that is:
  - `silent_sec` *(number | null)*: Seconds since the last sign of life: output of a command, a message of an ACP agent or a plugin, a call of a pull agent, a new state or text of an A2A agent or a web page. `null` for Vibe Island. A command that prints only at its end is silent until then, so a high number alone does not mean that it hangs.
  - `limit_sec` *(integer | null)*: The `duration_sec` at which the turn will be ended, as things stand; `null` for Vibe Island. The answer to `/start` has it too.
- **`POST /extend`** with `sid` and `task_timeout`, also a tool, gives a turn that is not over a new limit. It counts from the start of the turn, like the old one, so repeating the call does no harm. It never makes the time shorter: as long as the limit without the call is later, that one counts. The answer is like that of `/send`, with the `limit_sec` that counts now. It is `409` if the turn is over or its limit was reached, even if the agent has not ended yet, and `400` for Vibe Island.
- **After the limit** the turn is `failed`, now with `FAIL timeout after <n>s` for every kind of target; Sections 2.2, 9.1 and 9.2 have their own words for a batch, for a turn that waits for a person and for a pull target. What the agent has written and handed back until then stays, as after any turn. That needs an agent that writes while it works: a config should use such a mode of its command.
- **`steps`** in `/show` *(array of strings)*: The last things that the agent did, at most 5 with at most 100 characters each, the newest last, during the turn and after it: the titles of the tool calls of an ACP agent or a plugin, or, for a CLI target, the values of the field that its config names, such as `"steps": "json-field:item.command"`. Missing if the target does not tell.
- **`can_send`** *(boolean | null)*, next to `duration_sec` once the turn is over, also after a limit: `false` if `/send` would be `400` or `410`, `null` for Vibe Island. The rows of a batch do not have it, because they do not change any more. `true` is no promise: only the agent knows whether it still has the conversation.

### 9.7 Sessions: once, and under two names

**`key`** *(string, `1..100` characters)* in a `/start` with one task keeps it from being started twice:

- The same `key` once more MUST NOT start anything. The answer has the `sid` of the first call and `"repeated": true`, as long as the router keeps that session, also after a restart. If the first call is still being answered, the second waits for it.
- If any other field of the call has changed, it is `409`, with the `sid` next to `error`: this `key` stands for something else. Of `artifacts`, `name` and `sha256` count, not the `id`.
- If the first call has started nothing, the `key` is free again. After a turn that has failed it is not: a new try needs a new `key`.
- So a `/start` after which the task may be running (Section 5) can be repeated. A peer gets the `key` too, and knows what it has started. Where nobody knows, with Vibe Island and a peer of an older version, the second call is `409`: look at `/sessions`.
- In a batch it is `400`, because `run` does this there.

**`native_id`** *(string | null)* is what the agent itself calls the conversation. It is in the answers of `/start` and `/show` and in the rows of `/sessions`; `/sessions?native_id=<id>` has only the rows with this one, archived sessions too. All other calls take the `sid`.

- It is the `sessionId` of an ACP agent or a plugin, the `contextId` of an A2A agent, and for a CLI target with `resume` the `{id}` with which it goes on. If the output of the command has to tell that, it is `null` until then.
- For all others it is `null`: other CLI targets, pull targets, bridges and Vibe Island.
- It MUST match `[0-9A-Za-z][0-9A-Za-z._:-]{0,199}` as a whole, because it becomes an argument of a command and must not look like an option or a path. Any other one from a caller is `400`; one from an agent is shown as `null` and never reaches a command.

**Taking over:** `/start` with `target` and `native_id`, but without `text`, gives a conversation that began elsewhere a `sid`. No turn is started; `/send` goes on with it.

- `folder` should be the one in which it began, because some agents find it only there. A target that cannot do this is `400`, and so are a batch and a `text` next to `native_id`.
- **One conversation has one session.** If this router has a session with this `native_id` that is not archived, nothing is opened, whoever uses the conversation now: with the same `target` the answer has its `sid` and `"repeated": true`, with another one it is `409` with that `sid`. Otherwise two agents could work in it, such as `cli:codex` and `acp:codex-acp`.
- An ACP agent or a plugin opens the conversation at once, and it is `410` if it does not know it. If it can do both, `session/load` comes before `session/resume` here, because only that repeats the old text for `/show`. For a CLI target only the first `/send` shows whether the id is right.
- If the old text cannot be read, `history` is `false` in the answer, and in `/show` until the first `/send`. Until then `result` is empty and `found` is `false`, whatever the old text says.

**`occupancy`** in the rows of `/sessions` says whether another program on that machine, such as a terminal, has the conversation open: `local_active`, `idle` or `unknown`.

- `local_active` MUST mean that a process that is alive has this conversation open: a lock file that a killed terminal has left behind is not enough. `idle` MUST mean that the router has looked in a way that would have found such a process. Anything else is `unknown`, also after a search that failed or took more than 1 second. What the router itself has started does not count.
- It looks for `/sessions`, where the answer may be a few seconds old, and always anew before a `/send` or a take-over. Each agent needs a way of its own; without one, `occupancy` in `capabilities` is `false`.
- **If it is `local_active`, `/send` and a take-over are `409`** with the `error` `session occupied locally` and `next_step`. No parameter forces it. `unknown` stops nothing.
- For a plugin it is `unknown`. But when it has to open a conversation that is in use, it can give `occupied` as the `reason` in its error (Section 9.4), and that is this `409` too.

**`/archive`** takes `run` in the place of `sid`, for all sessions with this label, those of peers included. It ends no turn: a session whose turn is not over stays, and so does one whose peer does not answer. The answer is `{"run", "sessions": [{"sid"}]}`, with an `error` in the row of each session that stays. The call can be repeated.

### 9.8 Peers and older versions

The machine that has the target or the session finds out all of this. The router in between passes it on as it is, `native_id` without `<node>/`. With `check` it gives the peers 35 seconds in the place of 5.

- **An older peer** has none of the new fields in its answers. A missing field means the same as `unknown`.
- It would drop new fields of a request without a word. So `permission`, `native_id` and `/extend` MUST be `400` for its targets and sessions, and nothing was started. The router sees that a peer is older in its `/targets`, whose rows have no `capabilities`; if the peer does not answer that in time, it is `502` `node unreachable`, and nothing was started either. `task_timeout` is only a wish: `ignored` names it, also in the answer to `/send`. In a batch the router ends the turn itself, as before, so a shorter limit still counts there.
- **An older router in between** drops them too, but passes on the rows and answers of a newer peer. So a client that needs `permission`, `key` or `native_id` looks at `/targets` before it starts anything: if the rows without `node` have no `capabilities`, its own router is older, and it cannot have them.

### 9.9 Rules above that change

| Section | Change |
| --- | --- |
| 1, Auth | There are more keys than one: each inbox has its own, and below `/pull/` the main key is not the right one |
| 1, Content type | The answer to a `GET` of an artifact is the file, not JSON |
| 1, Request body | The body of an upload is the file, up to 50,000,000 bytes, and a larger one is `413` |
| 2 | The routes of `/pull/` and `/artifacts` have no MCP tool. `extend` is new, a route and a tool: 19 in all. `wait` also takes `attention` and `collect`, `start` and `send` also `artifacts` and `task_timeout`, `start` also `permission`, `key` and `native_id`, `targets` `check`, `sessions` `native_id`, and `archive` `run` in the place of `sid`; then its answer has `sessions`, and the check `tool-arguments` has to learn that the tool no longer always needs a `sid` |
| 2, rows of `/sessions` | They also have `native_id` and, if the turn is over, `occupancy` |
| 2.1 | A row has `ready` and `capabilities`, and may have `reason`, `next_step` and `description`. An entry that cannot be used is in the list too, and `config` tells of a file that cannot be read |
| 2.2 | An unknown `pull:` target is `400` too, and so are `artifacts` or a `permission` that the target cannot take. A batch with `wait: true` also takes `attention` and `collect` |
| 2.2, one task | `task_timeout` counts, and `ignored` can name it and `timeout`. `text` is left out if there is a `native_id`. The answer also has `native_id`, `permission` and `limit_sec`, and may have `repeated` and `history`. A target that is not ready is `503`, so a CLI target without its command gets no `sid`. A `502` can have `reason` and `next_step`. With a `key`, a call can be repeated after the three exceptions |
| 2.2, a batch | A `task_timeout` that is longer than the limit of the target counts too, the machine that has the session keeps the time, and a turn that reaches the limit of its target is `timed_out` as well. A task waits longer for a slot, and after that it is always `timed_out`. A task whose target is not ready is `failed` at once. A row with a `sid` has `permission` |
| 2.3, `activity` | `waiting_approval` is new, and `queued` is no longer only for batches; both are not over. The same goes for the `status` `queued` |
| 2.3, `attention` | `approval-required` is new. Any other value but `input-required` is still for Vibe Island. During a turn, it ends a wait if the caller asks for that, and the row of a batch has it too |
| 2.3, `duration_sec` | Next to it, here and in Sections 2 and 2.4, there are `silent_sec` and `limit_sec` during a turn, and `can_send` after it, but not in a batch |
| 2.3, rows | With `collect=true` they have `artifacts` and `output` |
| 2.4 | `artifacts` takes the place of `files`; no path is shown any more. `native_id`, `steps` and `history` are new, all outside the cap of Section 3 |
| 3, rule 1 | The output of a turn of a batch, and one that was handed out as an artifact, is kept after another `/send` too |
| 3, rule 2 | `/sessions` and `/pending` also show `waiting`, which has words of the agent |
| 3, rule 4 | `artifacts` is outside the cap |
| 4 | `/health` also counts `pull`; the check `health-counts` has to learn this kind |
| 5 | The `502` `file not carried: ...` is new; for it, the status that the peer gave is not passed on. A `/start` with a `key` can be repeated. `/targets?check=true` gives a peer more time |
| 6, plugins | `_meta.paihuo.waiting` in a `tool_call`, `"artifacts": true` in the manifest and then `resource_link`s in `session/prompt`, and `pull` as a reserved name. In the manifest also `description`, `permissions`, `approval` and `check`; in `_meta.paihuo` also `permission` and `check`, and `ready` in the answer; `data.paihuo` in an error; no end after 120 seconds of silence; `session/load` before `session/resume` when a conversation is taken over |
| 6, ACP and CLI targets | New in their config: `description` and `permissions`, for CLI targets also `check` and `steps` |
| 6, end of a session | `/archive` also takes a `run`, and then ends no turn |
| 6, A2A server | `metadata.paihuo` also takes `permission`, and has it in the answer |
| 6.1 | `gemini:web` hands back `artifacts` in the place of `files`, and a bridge can be `waiting_approval`. A bridge whose app is open without its port is `503` |
| 6.2 | `permission`: the level of the session counts. Time limit: `task_timeout` and `/extend` take the place of the `timeout` of the target. Restart: `key`, `native_id` and the level stay too |
| 7 | `400` also means a level that the target does not have, and a field or call that an older peer does not know. `404` is sure for `pull-` too. `409` also means a conversation that is open elsewhere, a `key` that stands for something else or whose first call is unclear, a take-over of a conversation that another target has, and `/extend` after the end or the limit of a turn. `410` also means a `lease` that is over, and a conversation that the agent does not know, `413` a file that is too large, and `429` a full inbox. `502` also means that a file could not be carried to a peer, `503` a target that is not ready |
