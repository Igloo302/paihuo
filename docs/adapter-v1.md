# Short-Lived Subprocess Adapter Protocol v1 (`subprocess-v1`)

Protocol v1 defines a minimal, language-agnostic, short-lived subprocess adapter contract for `paihuo` and a black-box contract verifier (`paihuo plugin test`). It coexists alongside existing long-lived ACP v1 plugins ([`docs/plugins.md`](plugins.md)); ACP v1 plugins remain unchanged.

> **Authoritative contract:** This document is the authoritative specification for Protocol v1 (`protocol: 1`), aligned 1:1 with `paihuo_adapter_v1.py`, `paihuo.py` (`SubAdapterJob`), and `paihuo plugin test`. Where earlier RFC drafts on [#69](https://github.com/Igloo302/paihuo/issues/69) used provisional names, the finalized field names here (`prompt`, `job_id`, `target`, `permission`, `max_chars`, `async`, `conclusion`, `raw_output`, `include_raw`, `hint`, `auth_hint`) are canonical.
>
> **Scope note:** This implementation is Unix-first (`start_new_session=True`, process-group `SIGTERM` → 2000ms → `SIGKILL`). Windows `.exe`/`.cmd`/`.bat` and `CREATE_NEW_PROCESS_GROUP` handling are deferred to [#70](https://github.com/Igloo302/paihuo/issues/70).

---

## 1. Naming & Explicit Allowlist

- **Executable naming:** `paihuo-adapter-{name}` where `{name}` matches `^[a-z0-9][a-z0-9-]{0,31}$` (reserved names `acp`, `cli`, `a2a`, `island`, `paihuo` cannot be used in `plugins.json`).
- **Executable bit:** The file must exist as a regular file with `+x` permission.
- **Explicit allowlist (`plugins.json`):** `paihuo` **never** silently scans `$PATH` to enable arbitrary `paihuo-adapter-*` binaries. An adapter is loaded only when explicitly listed in `plugins.json` with `"protocol": "subprocess-v1"`:

```json
[
  {
    "name": "echo",
    "protocol": "subprocess-v1",
    "path": "/path/to/paihuo-adapter-echo",
    "permission": "readonly",
    "timeout": 120,
    "env": ["MY_ADAPTER_OPT"]
  }
]
```

If `path` is omitted for an allowlisted `name`, `paihuo` resolves only `plugins/<name>/paihuo-adapter-<name>`, `plugins/paihuo-adapter-<name>`, or `paihuo-adapter-<name>` on `PATH`.

---

## 2. Subcommand Wire Contract (`protocol: 1`)

Each operation invokes `<adapter_path> <op>` as a short-lived child process in its own session (`start_new_session=True`), writes one UTF-8 JSON line (`...\n`) to stdin, and immediately closes stdin (EOF).

### Operations

| Op | Hard Timeout | Request JSON (stdin) | Success Response JSON (stdout, exit `0`) |
| --- | --- | --- | --- |
| `discover` | `<= 2000ms` | `{"protocol":1}` | `{"protocol":1,"ok":true,"name":"...","version":"...","tier":"standard"\|"experimental","status":"ready"\|...,"capabilities":{...},"targets":["..."],"hint":"","auth_hint":""}` |
| `start` | configurable (default `30000ms`) | `{"protocol":1,"job_id":"...","prompt":"...","target":"...","permission":"readonly"\|"work","max_chars":300,"async":false}` | `{"protocol":1,"ok":true,"job_id":"...","status":"done"\|"running"\|"queued","conclusion":"..."}` |
| `poll` | `<= 1500ms` | `{"protocol":1,"job_id":"..."}` | `{"protocol":1,"ok":true,"job_id":"...","status":"queued"\|"running"\|"done"\|"failed"\|"cancelled"}` |
| `extract` | configurable (default `15000ms`) | `{"protocol":1,"job_id":"...","include_raw":false,"max_chars":300}` | `{"protocol":1,"ok":true,"job_id":"...","conclusion":"...","raw_output":null\|"...","raw_chars":12,"truncated":false}` |
| `cancel` | configurable (default `10000ms`) | `{"protocol":1,"job_id":"..."}` | `{"protocol":1,"ok":true,"job_id":"...","status":"cancelled"}` |

### Rules

- **stdout purity & size limits:** stdout MUST contain ONLY a single valid UTF-8 JSON object (capped at 4 MiB) — no ANSI escape sequences, no banner text, and no extra lines. Write diagnostics to stderr (the runner keeps a rolling 4 KiB tail of stderr).
- **`start` payload fields:** Both `paihuo.py` (`SubAdapterJob`) and `paihuo plugin test` send `protocol`, `job_id`, `target`, `prompt`, `permission`, `max_chars`, and `async` (`false` for default/sync dispatch; `true` when requesting async execution on adapters with `capabilities.async: true`). Optional `cwd`, `model`, `effort`, and `timeout_ms` are included when applicable. `paihuo.py` also checks `RESULT:` lines in `extract` output (`raw_output` then `conclusion`) and stores `null` when empty so `/show?extract=result` reports `found: false`.
- **Forward compatibility (Postel):** Under `protocol: 1`, both `paihuo` and adapters MUST ignore unknown extra fields in JSON objects.
- **Exit codes:**
  - `0`: success, JSON MUST include `"ok": true`.
  - `1`: structured failure, JSON MUST include `"ok": false` and `"error": {"code": "...", "message": "...", "retryable": false, "hint": "..."}`.
  - Any other exit code, non-JSON stdout, or malformed envelope is reported by `paihuo` as `ADAPTER_CRASHED`; exceeding the timeout terminates the process group (`SIGTERM` → 2000ms → `SIGKILL`) and reports `ADAPTER_TIMEOUT`.
- **Standard error codes:** `NOT_INSTALLED`, `NEEDS_AUTH`, `AUTH_EXPIRED`, `INVALID_INPUT`, `JOB_NOT_FOUND`, `UPSTREAM_RATE_LIMIT`, `UPSTREAM_ERROR`, `TIMEOUT`, `CANCELLED`, `INTERNAL_ERROR`.
- **Conclusion & `extract` semantics:**
  - `conclusion` MUST be a single line, stripped of ANSI escape codes, with `len(conclusion) <= max_chars`.
  - `extract` MUST be idempotent (repeated calls return identical `conclusion` and counts).
  - When `include_raw` is `false`, `raw_output` MUST be `null`; when `true`, `raw_output` MUST be a string.
- **Async worker cleanup (`cancel`):** Adapters that declare `capabilities.async: true` and `capabilities.cancel: true` MUST record background worker PIDs inside `$PAIHUO_STATE_DIR` and terminate those worker processes on `cancel`.

---

## 3. Strict Environment Scrubbing

Every invocation receives a scrubbed environment:

- **Injected by `paihuo`:** `PAIHUO_PROTOCOL_VERSION=1`, `PAIHUO_STATE_DIR`, `PAIHUO_TIMEOUT_MS`, and `PAIHUO_TEST_MODE=1` (**only** in contract test mode, never in `--live` or server dispatch mode).
- **Passed through from host (if set):** `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `TMPDIR`, `TZ`, `LC_*`, plus any valid variable names explicitly declared in the `plugins.json` entry's `env` array.
- **Always stripped (even if listed in `env`):** `VIRTUAL_ENV`, `PYTHONPATH`, `NODE_OPTIONS`, all other `PAIHUO_*` variables, and every `token_env` variable referenced in `a2a-targets.json`, `nodes.json`, or `pull-targets.json`.

---

## 4. Black-Box Contract Verifier (`paihuo plugin test`)

Verify any adapter binary without starting the `paihuo` server or editing `plugins.json`:

```bash
paihuo plugin test tests/fixtures/paihuo-adapter-echo
paihuo plugin test /path/to/paihuo-adapter-mytool --json
paihuo plugin test /path/to/paihuo-adapter-mytool --live --prompt "Reply with ok" --strict --json
```

Exit codes: `0` all passed (skips allowed unless `--strict`), `1` failure (or skip with `--strict`), `2` invalid CLI arguments, `130` interrupted. Also respects `PAIHUO_JSON=1`.

| Check | Verifies |
| --- | --- |
| `T01` | Executable naming (`paihuo-adapter-{name}`) and `+x` permission |
| `T02` | `discover` SLA (`<= 2000ms`) and required schema (`name`, `version`, `tier`, `status`, `capabilities`, `hint`, `auth_hint`) |
| `T03` | stdout purity (single UTF-8 JSON object, no ANSI escapes or extra noise) |
| `T04` | Malformed stdin resilience (exit `1` + structured error JSON, no stdout corruption) |
| `T05` | Forward compatibility with unknown extra request fields (Postel principle) |
| `T06` | Invalid `job_id` returns `JOB_NOT_FOUND` |
| `T07` | Full lifecycle (`start` → `poll` → `extract(include_raw=true)`), both sync and async when `capabilities.async` is `true` |
| `T08` | `poll` is non-blocking (`<= 1500ms`) |
| `T09` | `conclusion` single-line boundary (`len <= max_chars`) and ANSI stripping |
| `T10` | `extract` idempotency and strict `include_raw` (`false` → `null`, `true` → string) |
| `T11` | `cancel` terminates background worker processes with zero orphans (`SKIP` if `capabilities.cancel` is not `true`, unless `--strict`) |

Reference fixture: [`tests/fixtures/paihuo-adapter-echo`](../tests/fixtures/paihuo-adapter-echo).
