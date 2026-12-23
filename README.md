# paihuo

本机 HTTP 桥：把 Vibe Island CLI、ACP agent、headless CLI，以及可选的实验性桌面/网页桥（`grokbot:desktop`、`gemini:web`）收成一套带 Bearer 密钥的 API，并同时提供原生 MCP（Streamable HTTP）入口。

A local HTTP bridge that exposes the Vibe Island CLI, ACP agents, headless CLIs, and optional experimental desktop/web bridges (`grokbot:desktop`, `gemini:web`) behind one Bearer-authenticated API, with a native MCP (Streamable HTTP) endpoint.

---

## 是什么 / What it is

**中文。** paihuo 在本机 `127.0.0.1:8977` 提供 HTTP API。Island 目标走 `~/.vibe-island/bin/island`；`acp:` 目标走本机 ACP 进程（stdio JSON-RPC）；`cli:` 目标把 prompt 填进 argv 后单次拉起本机 CLI。首次启动会在仓库目录生成 `api-key.txt`。支持 A2A 协议的 agent 可以直接给 ACP 和 CLI 目标派活，见下文「A2A 入口」。除 `GET /health` 和 A2A 的 Agent Card 外，请求都要带 `Authorization: Bearer <key>`。

**English.** paihuo listens on `127.0.0.1:8977`. Island targets go through `~/.vibe-island/bin/island`. Targets named `acp:<name>` spawn a local ACP process over stdio JSON-RPC. Targets named `cli:<name>` run a local CLI once, with the prompt inserted into argv. Agents that speak the A2A protocol can send tasks to ACP and CLI targets directly; see "A2A server" below. The first start writes `api-key.txt` in the repo directory. Every route except `GET /health` and the A2A Agent Cards requires `Authorization: Bearer <key>`.

依赖 / Requirements: macOS 或同类 Unix、Python 3.9 或更新版本（只用标准库 / standard library only）、可选的 Vibe Island CLI、可选的 Node/`npx`（Claude / Codex ACP）、可选的 headless CLI（`claude`、`codex`、`grok`、`opencode`）。

---

## 架构 / Architecture

```
Client: HTTP API, or A2A under /a2a/<target>/
  |  Authorization: Bearer <api-key>
  v
paihuo  (127.0.0.1:8977)
  |-- Island CLI     ~/.vibe-island/bin/island --json ...
  |-- ACP agents     acp-targets.json  ->  stdio JSON-RPC
  |                    examples/mock_acp.py | claude-agent-acp | codex-acp
  |-- headless CLI   cli-targets.json  ->  argv, no shell, 600s by default
  |                    claude -p | codex exec | grok -p | opencode run
  |-- grokbot:desktop  grokbot_desktop.py -> local CDP (experimental, 1 concurrent)
  |-- gemini:web       gemini_web.py      -> local Chrome CDP (experimental, 1 concurrent)
  |-- MCP endpoint     POST /mcp (Streamable HTTP, JSON-RPC 2.0)
  +-- local state    api-key.txt
                     registry.json
                     logs/<sid>.md
                     logs/<sid>.<n>.md       (A2A: earlier turns)
                     logs/<sid>.stderr.log
                     workspace/
                     chrome-profile/ (optional, Gemini Web dedicated profile)
```

`/start` 可带 `run`，之后用 `/wait?run=` 等这一批会话。ACP 会话空闲 15 分钟后回收，最多同时 4 路。CLI 目标是单次进程，输出边运行边写入 `logs/<sid>.md`，registry 只保留结论行。

`/start` may include `run`; `/wait?run=` then waits for that batch. Idle ACP sessions expire after 15 minutes. At most 4 ACP sessions run at once. A CLI target is a one-shot process: stdout goes to `logs/<sid>.md` while it runs, and the registry keeps only the conclusion line.

ACP 一轮默认最长 10 分钟，可用目标的 `timeout` 调整；没有工具在运行时，连续 120 秒没有输出也算失败。paihuo 停止或重启后，没跑完的 ACP / CLI 会话记为 `failed`；空闲的 ACP 会话记为 `done`，不能再 `/send`。

An ACP turn may take 10 minutes, or the `timeout` of its target. It also fails after 120 seconds without output, unless a tool is running. When paihuo stops or restarts, unfinished ACP and CLI sessions become `failed`. Idle ACP sessions become `done` and no longer accept `/send`.

---

## 安装 / Install

```bash
git clone <this-repo> paihuo
cd paihuo
cp acp-targets.example.json acp-targets.json
cp cli-targets.example.json cli-targets.json
python3 paihuo.py
# 另开终端 / in another terminal:
curl -s http://127.0.0.1:8977/health
KEY=$(cat api-key.txt)
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8977/targets
```

Island 会话需要已安装 Vibe Island CLI。只用 ACP 或 CLI 时，分别配好 `acp-targets.json`、`cli-targets.json` 即可：没装 Island 时，`/sessions`、`/pending`、`/targets` 只返回 ACP 和 CLI 部分，并带 `"island": "missing"`。Island 装了但出错时带 `"island": "error"`，原因在 `stderr`。

Island sessions need the Vibe Island CLI. ACP-only or CLI-only use just needs the matching targets file: without Island, `/sessions`, `/pending` and `/targets` return the ACP and CLI part and add `"island": "missing"`. If Island is installed but fails, they add `"island": "error"` and the reason is in `stderr`.

用 `npx` 的 ACP 目标首次启动要先下载，可能超过 30 秒的启动时限。先在终端里手动跑一次即可。

ACP targets that use `npx` download on first use, which can exceed the 30-second start limit. Run the command once in a terminal first.

默认端口是 8977，可用环境变量 `PAIHUO_PORT` 改成 1 到 65535 之间的值；值无效时不会启动。监听地址固定为 `127.0.0.1`。用 launchd 时，把它加进 plist 的 `EnvironmentVariables`。

The default port is 8977. Set the environment variable `PAIHUO_PORT` to use another one, from 1 to 65535; paihuo does not start with a bad value. The address is always `127.0.0.1`. With launchd, add the variable to `EnvironmentVariables` in the plist.

```bash
PAIHUO_PORT=9000 python3 paihuo.py
```

一个目录只能运行一个 paihuo。需要同时运行两个时，给第二个单独一份目录，并用不同的端口。

Only one paihuo can run in a folder. To run two at once, give the second one its own copy of the folder and another port.

### launchd（可选 / optional）

把路径换成你的用户目录和仓库位置。不要把真实密钥写进 plist。

Replace the paths with your home directory and checkout. Do not put the API key in the plist.

`~/Library/LaunchAgents/com.igloo.paihuo.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>/Users/YOU</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/Users/YOU/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/Users/YOU/.vibe-island/bin</string>
  </dict>
  <key>KeepAlive</key>
  <true/>
  <key>Label</key>
  <string>com.igloo.paihuo</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>/Users/YOU/Projects/paihuo/paihuo.py</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardErrorPath</key>
  <string>/Users/YOU/Projects/paihuo/stderr.log</string>
  <key>StandardOutPath</key>
  <string>/Users/YOU/Projects/paihuo/stdout.log</string>
  <key>WorkingDirectory</key>
  <string>/Users/YOU/Projects/paihuo</string>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.igloo.paihuo.plist
```

### Tailscale Serve（可选 / optional）

进程继续只听本机。若要在自己的 Tailnet 里访问，可用 Serve 反代到 loopback。不要开 Funnel，也不要把端口绑到 `0.0.0.0`。

Keep the process on loopback. To reach it from your own tailnet, proxy with Serve. Do not enable Funnel, and do not bind the port to `0.0.0.0`.

```bash
tailscale serve --bg 8977
tailscale serve status
# 关闭 / disable:
tailscale serve --https=443 off
```

Tailnet 内的调用仍要带 Bearer 密钥，只有 `/health` 和 A2A 的 Agent Card 不用：Tailnet 里的人都能看到版本号和目标数量，也能试出某个名字的 ACP / CLI 目标是否存在。

Callers on the tailnet still need the Bearer key, except for `/health` and the A2A Agent Cards: anyone on the tailnet can see the version and the number of targets, and can find out whether an ACP or CLI target of a given name exists.

### 清理旧会话（可选 / optional）

默认保留全部 ACP / CLI 会话记录和日志。设置环境变量 `PAIHUO_KEEP_DAYS`（整数天，`0` 或不设表示全部保留）后，paihuo 在启动时和之后大约每小时清理一次：已结束、且最后活动早于这个天数的 ACP / CLI 会话（包括已归档的），会从 `registry.json` 和所属的 `run` 里删除，`logs/<sid>.md`、`logs/<sid>.stderr.log` 和 A2A 会话的 `logs/<sid>.<n>.md` 一并删除，无法恢复。最后活动取启动时间和前两个日志文件修改时间中最晚的一个。

By default every ACP and CLI session and its logs are kept. Set the environment variable `PAIHUO_KEEP_DAYS` (whole days; `0` or unset keeps everything) and paihuo cleans up at start and about once an hour. ACP and CLI sessions that are over, archived ones included, and whose last activity is older than that are removed from `registry.json` and from their `run`, and `logs/<sid>.md`, `logs/<sid>.stderr.log` and the `logs/<sid>.<n>.md` of A2A sessions are deleted for good. Last activity is the start time or the last change of either of the first two log files, whichever is latest.

```bash
PAIHUO_KEEP_DAYS=30 python3 paihuo.py
```

用 launchd 时，把它加进 plist 的 `EnvironmentVariables`。值不是整数天时，paihuo 报错并拒绝启动。运行中的会话、Island 会话和 `logs/` 里的其他文件不会被清理。清理之后，`/show`、`/wait` 查这个 `sid` 返回 404；`run` 里的会话全部清理后，`/wait?run=` 也返回 404。日志删不掉时，会话记录保留，下次再试。

With launchd, add it to `EnvironmentVariables` in the plist. paihuo refuses to start if the value is not a whole number of days. Running sessions, Island sessions and other files in `logs/` are never removed. Afterwards `/show` and `/wait` return 404 for that `sid`, and `/wait?run=` does too once every session of the run is gone. If a log cannot be deleted, the session stays listed and is tried again next time.

### 允许的工作目录（可选 / optional）

`/start` 的 `folder` 指定 ACP / CLI 任务在哪个目录里运行。默认只能用你的用户目录里的目录，但用户目录本身、其中第一层的隐藏目录（如 `~/.ssh`、`~/.config`）和 `~/Library`，连同它们下面的目录，都会被拒绝，因为里面有各种凭据。

The `folder` of `/start` is the directory an ACP or CLI task runs in. By default it has to be inside your home directory. The home directory itself is refused, and so are hidden directories directly in it (such as `~/.ssh` and `~/.config`), `~/Library`, and everything below them, because they hold credentials.

要用别的目录，设置环境变量 `PAIHUO_FOLDERS`，多个目录用 `:` 隔开，每个写绝对路径或以 `~` 开头。列出的目录和它下面的所有目录都可以用，包括隐藏目录。设置后默认范围不再生效，用户目录里要用的也得列出来。

To use other directories, set the environment variable `PAIHUO_FOLDERS`. Separate them with `:`; each one is an absolute path or begins with `~`. A listed directory can be used, and so can everything below it, hidden directories included. The list replaces the default, so also list what you need from your home directory.

```bash
PAIHUO_FOLDERS=~/code:/Volumes/Work python3 paihuo.py
```

用 launchd 时，把它加进 plist 的 `EnvironmentVariables`。有一项是相对路径、是空的或不是现有目录时，paihuo 报错并拒绝启动。

With launchd, add it to `EnvironmentVariables` in the plist. paihuo refuses to start if an entry is relative, empty or not an existing directory.

无论怎么设置，`paihuo.py` 所在的目录、它里面的一切和它的各级上级目录始终会被拒绝，因为 `api-key.txt`、`registry.json` 和 `logs/` 在那里；只有 `workspace/` 和它下面的目录不受这条限制。所以 paihuo 放在 `~/code/paihuo` 时，`folder` 不能是 `~/code`，但可以是 `~/code/app`。符号链接按它指向的真实目录判断，任务也在真实目录里运行。

Whatever you set, the directory that holds `paihuo.py`, everything in it and every directory above it are refused, because `api-key.txt`, `registry.json` and `logs/` are there. Only `workspace/` and what is below it are exempt from this rule. So with paihuo in `~/code/paihuo`, `folder` cannot be `~/code`, but it can be `~/code/app`. A symbolic link counts as the real directory it leads to, and the task runs in that real directory.

---

## API

除 `/health` 和 A2A 的 Agent Card 外均需 Bearer。JSON 请求体。默认超时 60 秒。

All routes except `/health` and the A2A Agent Cards need the Bearer key. POST bodies are JSON. Default timeout is 60 seconds.

| 方法 | 路径 | 说明 / Notes |
| --- | --- | --- |
| GET | `/health` | 无鉴权，返回版本号和各类目标的数量 / no auth, returns the version and the number of targets of each kind |
| GET | `/sessions` | Island、ACP、CLI 的会话合成一张列表，新的在前；字段见下文 / Island, ACP and CLI sessions in one list, newest first; see below for the fields |
| GET | `/pending` | `attention` 非空的会话，顺序和字段同 `/sessions` / sessions with non-empty `attention`, with the order and fields of `/sessions` |
| GET | `/usage` | Island `usage` |
| GET | `/earlier?limit=` | 默认 20，最大 50 / default 20, max 50 |
| GET | `/find?q=&timeout=` | 搜索，`q` 必填；默认 30s，最大 600s / search, `q` required; default 30s, max 600s |
| GET | `/wait?sid=` 或 `run=` `&timeout=` | 等到 `waiting_for_input` / `done` / `failed`；默认 120s，最大 600s。未知的 `run` 返回 404；同一次请求里连续 15s 在 Island 找不到的会话记为 `missing`。每个会话都带耗时和退出码，见下文 / default 120s, max 600s. An unknown `run` is 404; a session Island has not listed for 15s within one request is `missing`. Every session comes with its duration and exit code, see below |
| GET | `/targets` | Island 目标 + `acp:<name>` + `cli:<name>` + `grokbot:desktop` + `gemini:web` |
| GET | `/show?sid=&limit=&offset=&extract=result` | 会话内容；`extract=result` 取最后一行 `RESULT:`。ACP 会话只含最近一轮的文字回复。CLI 会话运行中返回已写出的输出，`extract=result` 要等命令结束。ACP / CLI 的 `limit` 按行计，`0` 不返回条目。响应带耗时和退出码，见下文 / session content; `extract=result` returns the last `RESULT:` line. ACP sessions hold only the text of the latest turn. A running CLI session returns what it has written so far; `extract=result` has to wait for its end. For ACP / CLI, `limit` counts lines; `0` returns none. The response has the duration and the exit code, see below |
| GET | `/tasks?pending=` | Island `tasks` |
| GET | `/inbox?limit=` | Island `inbox` |
| POST | `/start` | `target`, `text`；可选 `folder` `model` `effort` `run` `report`。`acp:<name>` 走 ACP，`cli:<name>` 走 headless CLI，这两类不支持 `model` `effort`，会列在响应的 `ignored` 里。`grokbot:desktop` 用 `model` 指定 bot 名称或 ID，不支持 `folder` `effort`；`gemini:web` 不支持 `folder` `model` `effort`（均列在 `ignored` 里）。ACP / CLI 的 `folder` 是运行目录，写绝对路径或以 `~` 开头；相对路径、目录不存在返回 400，不允许的目录返回 403。Island 的 `folder` 原样传给 Island CLI / ACP and CLI targets do not support `model` and `effort`; the response lists them in `ignored`. `grokbot:desktop` uses `model` to select a bot by name or id and ignores `folder`/`effort`; `gemini:web` ignores `folder`/`model`/`effort`. For ACP and CLI, `folder` is the directory to run in: an absolute path, or one that begins with `~`. A relative path or a missing directory is 400, a directory that is not allowed is 403. For Island, `folder` goes to the Island CLI unchanged |
| POST | `/send` | `sid`, `text`；Island 可选 `steer`。支持 ACP、Island、`grokbot:desktop`、`gemini:web`；CLI 会话返回 400 / supports ACP, Island, `grokbot:desktop`, and `gemini:web`; CLI sessions return 400 |
| POST | `/archive` | `sid`；本地会话（ACP / CLI / `grokbot:desktop` / `gemini:web`）会结束任务并从列表隐藏，日志保留 / local sessions: end the task, hide the session, keep its log |
| POST | `/stop` | `sid`；ACP / CLI 会结束进程组，`grokbot:desktop` / `gemini:web` 会请求停止当前轮；状态记为 `done`，已失败的保持 `failed` / ACP and CLI end the process group; `grokbot:desktop` and `gemini:web` interrupt the active turn; the session becomes `done`, a failed one stays `failed` |
| POST | `/resume` `/restart` | `sid`；本地会话（ACP / CLI / `grokbot:desktop` / `gemini:web`）返回 400 / local sessions return 400 |
| POST | `/mcp` | 原生 MCP（Streamable HTTP，JSON-RPC 2.0）入口；`GET /mcp` 返回 405（`Allow: POST, DELETE`），`DELETE /mcp` 返回 204 / native MCP Streamable HTTP (JSON-RPC 2.0) endpoint; `GET /mcp` returns 405 (`Allow: POST, DELETE`), `DELETE /mcp` returns 204 |
| GET | `/a2a/<target>/.well-known/agent-card.json` | 无鉴权，一个 ACP / CLI 目标的 Agent Card，见「A2A 入口」 / no auth, the Agent Card of one ACP or CLI target, see "A2A server" |
| POST | `/a2a/<target>/` | 发给这个目标的 A2A 请求（JSON-RPC），见「A2A 入口」 / A2A calls to this target (JSON-RPC), see "A2A server" |

`/health` 返回的 JSON：

The JSON that `/health` returns:

```json
{"status": "ok", "version": "0.1.0", "targets": {"island": 3, "acp": 2, "cli": 1, "grokbot": 1, "gemini": 1}, "island": "ok"}
```

`targets` 只有数量，名字要带密钥查 `/targets`。最后的 `island` 是 Island 的状态：`ok`、`missing`（没装）或 `error`（出错，或 5 秒内没有回答）；后两种情况下它的目标数是 `null`。

`targets` holds only counts; the names are in `/targets`, which needs the key. The last field, `island`, is the state of Island: `ok`, `missing` (not installed) or `error` (it failed, or gave no answer within 5 seconds). In the last two cases its count is `null`.

Island 的结果保留 30 秒，之后的下一次请求会重新查询，最多等 5 秒；查询期间，其他请求可能拿到最多 1 分钟前的结果。ACP 和 CLI 的数量每次都从配置文件读取，文件有问题时记为 0。

The answer from Island is kept for 30 seconds. The next request after that asks again and may take up to 5 seconds; meanwhile other requests may get an answer up to 1 minute old. The ACP and CLI counts are read from the config files each time; a broken file counts as 0.

`report: true` 时会在任务末尾追加：做完最后一行输出 `RESULT: <一句话结论>`，失败输出 `RESULT: FAIL <原因>`。

When `report` is true, the task text gets a suffix asking the agent to end with `RESULT: <one-line conclusion>` or `RESULT: FAIL <reason>`.

ACP 一轮出错，或因拒绝、超出长度提前结束又没有 `RESULT:` 行时，`extract=result` 返回 `FAIL <原因>`。agent 自己返回的错误（例如限流）不会结束会话，可以再 `/send`；但 4 个名额用满时，新任务会先结束闲置最久的失败会话；由 A2A 启动、这一轮已经结束的会话也会这样让出名额。

If an ACP turn fails, or ends early without a `RESULT:` line (refusal, length limit), `extract=result` returns `FAIL <reason>`. An error reported by the agent itself, such as a rate limit, does not end the session: `/send` again. When all 4 slots are taken, a new task ends the failed session that has been idle for longest. A session started through A2A gives up its slot in the same way as soon as its turn is over.

`/wait` 的响应（用 `run=` 时是其中每一行）和 `/show` 的响应带有两个字段：

The response of `/wait` (with `run=`, every row in it) and of `/show` has two more fields:

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `duration_sec` | 秒数，一位小数。CLI 从启动命令算到命令退出，ACP 是最近一轮的耗时。还在运行时，是到目前为止的时间 / seconds with one decimal. For CLI, from the launch of the command to its exit; for ACP, the time of the latest turn. While it runs, the time so far |
| `process_exit_code` | 进程的退出码，被信号结束时是负数，例如 `-15`；还在运行时是 `null`。CLI 在超时或 `/stop` 之后也有。ACP 只有 agent 自己退出时才有，由 paihuo 结束的（超时、`/stop`、闲置回收、paihuo 停止）是 `null` / the exit code of the process, negative if a signal ended it, such as `-15`; `null` while it runs. A CLI session also has it after a timeout or `/stop`. An ACP session has it only if the agent exited by itself; if paihuo ended the agent (timeout, `/stop`, idle session, paihuo stopping), it is `null` |

不知道的值是 `null`：Island 会话、没能启动的命令、被 paihuo 重启打断的会话、旧版本留下的记录。`exit_code` 是另一回事：它是 paihuo 或 Island 命令本身的状态。

A value that is not known is `null`: Island sessions, commands that could not be started, sessions cut off by a restart of paihuo, and records of an older version. `exit_code` is something else: the status of paihuo or of the Island command.

`/sessions` 和 `/pending` 的每一行，不论来自 Island、ACP 还是 CLI，字段都相同：

Every row of `/sessions` and `/pending` has the same fields, whether it comes from Island, ACP or CLI:

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `sid` | 会话编号 / session ID |
| `kind` | `island`、`acp`、`cli`、`grokbot` 或 `gemini` / `island`, `acp`, `cli`, `grokbot`, or `gemini` |
| `target` | `/start` 用的目标，例如 `cli:codex`；不是由 paihuo 启动的 Island 会话是 `null` / the target given to `/start`, such as `cli:codex`; `null` for an Island session that paihuo did not start |
| `agent` | agent 名称，ACP / CLI 与 `target` 相同 / name of the agent; for ACP / CLI the same as `target` |
| `activity` | 状态：`processing`、`waiting_for_input`、`done`、`failed` 等 / the state: `processing`, `waiting_for_input`, `done`, `failed` and so on |
| `attention` | Island 会话在等你处理的事；ACP / CLI 是空字符串 / what an Island session needs from you; `""` for ACP / CLI |
| `result` | 结论行，与结束后 `/show?extract=result` 的结果相同；还在运行或没有结论时是空字符串。Island 会话是 `null`，要用 `/show` 查 / the conclusion line, the same as `/show?extract=result` gives after the end; `""` while it runs or if there is none. `null` for Island sessions: ask `/show` |
| `duration_sec`、`process_exit_code` | 见上表 / see the table above |
| `project` | 项目名。ACP / CLI 是运行目录的最后一级，没有记录目录时是空字符串 / name of the project. For ACP / CLI the last part of the folder it runs in, `""` if none was recorded |
| `preview` | `{"user": "..."}`，一小段预览文字，最多 80 字符 / `{"user": "..."}`, a short preview text of at most 80 characters |
| `createdAt` | 开始时间。ACP / CLI 用 ISO 8601（UTC），Island 的值原样返回 / start time. ISO 8601 in UTC for ACP / CLI; the value from Island is passed on unchanged |
| `mine` | 是否由 paihuo 启动 / whether paihuo started it |

列表按 `createdAt` 从新到旧排列。读不出时间的行保持原来的顺序，排在最后。

The list is sorted by `createdAt`, newest first. Rows whose time cannot be read keep their order and come last.

ACP / CLI 会话的结论在这一轮或这个任务结束时定下，之后写进日志的内容不会改变它。

The result of an ACP or CLI session is settled when its turn or job ends. Text written to the log later does not change it.

`/sessions`、`/pending`、`/targets` 的 `stdout` 不截断。其他响应最多 6000 字符。`/show` 超出时先清空 `markdown`（`markdown_truncated`），再丢弃最早的条目（`truncated`），JSON 始终可解析，用 `limit` / `offset` 翻页。其他 Island 输出超出时直接截断，并在响应里带 `"truncated": true`。

The `stdout` of `/sessions`, `/pending` and `/targets` is never cut. Elsewhere it holds at most 6000 characters. `/show` first empties `markdown` (`markdown_truncated`), then drops the oldest items (`truncated`), so the JSON always parses; page with `limit` / `offset`. Other Island output is cut off and the response has `"truncated": true`.

---

## MCP 入口 / MCP endpoint (Streamable HTTP)

**中文。** `paihuo.py` 在 `http://127.0.0.1:8977/mcp`（也接受 `/mcp/`）提供原生 **MCP Streamable HTTP** 入口（JSON-RPC 2.0 over `POST /mcp`；`GET /mcp` 返回 `405`，`DELETE /mcp` 返回 `204`），复用 `api-key.txt` 的 Bearer 鉴权与现有 HTTP 处理逻辑。提供 4 个工具：`targets`、`start`、`wait`、`show`（支持 `limit: 0` 与 `extract: "result"`）。

**English.** `paihuo.py` serves a native **MCP Streamable HTTP** endpoint at `http://127.0.0.1:8977/mcp` (and `/mcp/`), speaking JSON-RPC 2.0 over `POST /mcp` (`GET /mcp` returns `405`, `DELETE /mcp` returns `204`). It reuses the `api-key.txt` Bearer key and the HTTP route logic, exposing 4 tools: `targets`, `start`, `wait`, and `show` (including `limit: 0` and `extract: "result"`).

客户端配置 / Client setup:
- Transport: **Streamable HTTP**
- URL: 本机为 `http://127.0.0.1:8977/mcp`；跨设备仅建议通过 Tailscale Serve（`https://<tailnet-host>/mcp`）或自有受控 HTTPS 隧道访问，保持 `paihuo.py` 只监听 `127.0.0.1`
- Header: `Authorization: Bearer <api-key.txt 内容>`（勿将密钥放在 URL 查询参数中）

```bash
KEY=$(cat api-key.txt)
curl -sS -X POST http://127.0.0.1:8977/mcp \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
curl -sS -X POST http://127.0.0.1:8977/mcp \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"targets","arguments":{}}}'
```

---

## 实验性桥接目标 / Experimental bridge targets

两个桥接模块都是可选的纯标准库文件（`grokbot_desktop.py`、`gemini_web.py`），仅通过本机回环 CDP 通信，不读取浏览器或应用的登录凭据文件；缺失对应文件时，对应目标不会出现在 `/targets` 中，`/health` 中计数为 `0`。

Both bridges are optional stdlib-only modules (`grokbot_desktop.py`, `gemini_web.py`) that speak only to local loopback CDP ports without reading login-state files. If a module file is absent, its target is omitted from `/targets` and counted as `0` in `/health`.

### `grokbot:desktop`（实验性 / Experimental）

- 通过本机 CDP 连接 Grok Bot 桌面端（默认端口 `9333`，环境变量 `GROKBOT_CDP_PORT`、`GROKBOT_APP`），最多同时 1 路，单轮默认上限 600 秒。
- `/start` 中可用 `model` 指定 bot 名称或 ID；`folder` 与 `effort` 会列入 `ignored`。支持 `/send` 复用同一 bot 继续对话、`/stop` 中断当前轮、`/archive` 归档。
- Grok Bot 没开时，paihuo 会带调试端口启动它。已经开着但没有调试端口时，这一轮会失败并说明原因；paihuo 不会关掉它，请先自己退出再派活。
- Connects to the Grok Bot desktop app over local CDP (`GROKBOT_CDP_PORT` default `9333`, `GROKBOT_APP` default `/Applications/Grok Bot.app`). Concurrency is limited to 1; default turn timeout is 600 seconds. Use `model` on `/start` to select a bot by name or id (`folder` and `effort` are listed in `ignored`). Supports multi-turn `/send`, `/stop`, and `/archive`. If Grok Bot is not running, paihuo starts it with the debug port. If it is open without that port, the turn fails and says so; paihuo never quits it, so quit it yourself before you dispatch.

### `gemini:web`（实验性 / Experimental）

- 通过本机 Chrome CDP 操作 `gemini.google.com`（默认端口 `9222`，环境变量 `GEMINI_CDP_PORT` / `CHROME_CDP_PORT`、`GEMINI_CDP_WS_URL`、`GEMINI_CHROME_BIN`、`GEMINI_CHROME_PROFILE`、`GEMINI_WEB_URL`），最多同时 1 路，单轮默认上限 600 秒。
- 可用 `python3 gemini_web.py check` 检查 CDP 状态，或用 `python3 gemini_web.py launch` 启动专用 Chrome profile（默认存放在仓库目录下的 `chrome-profile/`，权限 `0700`，已加入 `.gitignore`，不触碰系统默认 Chrome profile），手动登录一次后即可使用。
- `/start` 忽略 `folder`、`model`、`effort`（列入 `ignored`）。支持 `/send` 在原标签页继续对话（标签页已关时重新打开原对话，不会用别的 Gemini 标签页）、`/stop` 点击停止按钮、`/archive` 归档。
- Drives `gemini.google.com` over local Chrome CDP (`GEMINI_CDP_PORT` / `CHROME_CDP_PORT` default `9222`, optional `GEMINI_CDP_WS_URL`, `GEMINI_CHROME_BIN`, `GEMINI_CHROME_PROFILE`, `GEMINI_WEB_URL`). Concurrency is limited to 1; default turn timeout is 600 seconds. Run `python3 gemini_web.py check` to inspect CDP status or `python3 gemini_web.py launch` to open a dedicated Chrome profile (default `./chrome-profile/`, mode `0700`, gitignored; never touches the default browser profile). `/start` ignores `folder`, `model`, and `effort`. `/send` goes on in the original tab; if that is closed, it opens the conversation again and never uses another Gemini tab. Also supports `/stop`, and `/archive`.

---

## 让别的 agent 来派活 / Let another agent dispatch

[`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md) 是写给 agent 看的说明：怎么派活、等结果、查状态，出错怎么办，哪些事不能做。能跑命令或能发 HTTP 的 Personal Agent 都可以用，不需要支持 MCP。接入分三步：

[`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md) is a guide written for an agent, in Chinese: how to hand out a task, wait for it and check on it, what to do about errors, and what not to do. Any personal agent that can run commands or send HTTP requests can use it; it does not need MCP. Three steps:

1. 把 `skills/paihuo` 文件夹复制到 agent 放 Skill 的地方，例如 Claude Code 是 `~/.claude/skills/`。没有 Skill 功能的 agent，把 `SKILL.md` 的内容贴进它的自定义指令 / Copy the folder `skills/paihuo` to where the agent keeps its skills, for example `~/.claude/skills/` for Claude Code. If the agent has no skills, paste the content of `SKILL.md` into its custom instructions
2. 把里面的 `PAIHUO_DIR` 改成你的 `paihuo.py` 所在目录；换过端口的，把 8977 也改掉 / Set `PAIHUO_DIR` in it to the directory that holds your `paihuo.py`; if you use another port, change 8977 too
3. 只能发 HTTP 的 agent，把 `api-key.txt` 里的密钥填进它的密钥设置，不要发在聊天里 / For an agent that can only send HTTP, enter the key from `api-key.txt` in its settings for secrets, not in the chat

agent 要在这台电脑上运行，才能连到 `127.0.0.1`；在云端运行的连不上。能读 `api-key.txt` 的 agent 可以使用 paihuo 的全部功能，只给信任的 agent 接入。

The agent has to run on this computer to reach `127.0.0.1`; one that runs in the cloud cannot. An agent that can read `api-key.txt` can use everything paihuo offers, so connect only agents you trust.

---

## A2A 入口 / A2A server

支持 [A2A 协议](https://a2a-protocol.org)的 agent 可以直接给 paihuo 派活，不用写适配。每个 ACP / CLI 目标有自己的地址，以 `/` 结尾：

Agents that speak the [A2A protocol](https://a2a-protocol.org) can send tasks to paihuo directly, without an adapter. Every ACP and CLI target has its own address, which ends in `/`:

```
http://127.0.0.1:8977/a2a/acp:mock/
http://127.0.0.1:8977/a2a/cli:codex/
```

调用方要配置两样：这个地址，和作为 Bearer token 的密钥（`api-key.txt` 的内容）。目标的介绍（Agent Card）在这个地址后面的 `.well-known/agent-card.json`，不用密钥。`http://127.0.0.1:8977/` 本身没有 Agent Card，Island 目标也没有。

A caller needs two settings: this address, and the key (the content of `api-key.txt`) as its Bearer token. The description of the target, its Agent Card, is at `.well-known/agent-card.json` below the address and needs no key. `http://127.0.0.1:8977/` itself has no Agent Card, and neither have Island targets.

Hermes 的 `~/.hermes/config.yaml` 示例，按它的文档写成，还没有用真实的 Hermes 试过：

An example for `~/.hermes/config.yaml` of Hermes. It follows the Hermes documentation and has not been tried with a real Hermes:

```yaml
a2a_agents:
  codex:
    url: "http://127.0.0.1:8977/a2a/acp:codex-acp/"
    auth: { type: bearer, token: "<key>" }
    timeout: 660
```

用 curl 试一下：

Try it with curl:

```bash
KEY=$(cat api-key.txt)
curl -s http://127.0.0.1:8977/a2a/acp:mock/.well-known/agent-card.json
curl -s http://127.0.0.1:8977/a2a/acp:mock/ \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message":
       {"messageId": "m1", "role": "ROLE_USER", "contextId": "demo",
        "parts": [{"text": "hello"}]}}}'
```

第二个命令的回答（`id` 和时间每次不同，这里分了行）：

The answer to the second command (`id` and time differ each time; line breaks added):

```json
{"jsonrpc": "2.0", "id": 1, "result": {"task": {
  "id": "acp-7130d845-be43-4486-8e26-8a5f85d70c33", "contextId": "demo",
  "status": {"state": "TASK_STATE_COMPLETED", "timestamp": "2026-12-23T16:12:49.224Z"},
  "artifacts": [{"artifactId": "output", "name": "output",
    "parts": [{"text": "mock acp received: hello\nRESULT: mock acp ok"}]}],
  "metadata": {"paihuo": {
    "sid": "acp-7130d845-be43-4486-8e26-8a5f85d70c33", "result": "mock acp ok"}}}}}
```

支持 A2A 1.0 和 0.3，按方法名区分。用官方 Python SDK（a2a-sdk 1.4.1）试过这两个版本。

A2A 1.0 and 0.3 both work; the name of the method tells them apart. Both were tried with the official Python SDK (a2a-sdk 1.4.1).

| 1.0 | 0.3 | 说明 / Notes |
| --- | --- | --- |
| `SendMessage` | `message/send` | 派一个任务，等到它结束再回答。要马上得到任务编号，1.0 设 `configuration.returnImmediately: true`，0.3 设 `configuration.blocking: false` / starts a task and answers when it is over. To get the task ID at once, set `configuration.returnImmediately: true` in 1.0, `configuration.blocking: false` in 0.3 |
| `GetTask` | `tasks/get` | 一个任务的状态和结果 / the state and the result of a task |
| `CancelTask` | `tasks/cancel` | 结束运行中的任务，等于 `/stop` / ends a running task, like `/stop` |
| `ListTasks` | — | 这个目标的 A2A 任务，最近变化的在前 / the A2A tasks of this target, latest change first |

等待期间，paihuo 每 2 秒发一个空格，所以只限制「多久没有数据」的客户端不会超时。限制总时长的客户端，要把时限设得比任务长，或者马上取回任务编号，再用 `GetTask` 查。客户端断开后，任务继续运行。

While a client waits, paihuo sends a space every 2 seconds, so a client that only limits the time without data does not time out. A client that limits the total time needs a limit longer than the task; or it can take the task ID at once and ask with `GetTask`. If the client disconnects, the task goes on.

任务结束后的状态：

The state of a task that is over:

| 状态 / State | 内容 / Content |
| --- | --- |
| `completed` | agent 的文字在 `artifacts` 里 / the text of the agent is in `artifacts` |
| `failed` | 原因在 `status.message` 里，后面是 agent 已写出的文字。结论是 `FAIL` 时也算失败；但 CLI 命令正常退出时，只有 `RESULT: FAIL` 行才算 / the reason is in `status.message`, followed by what the agent wrote. A result that begins with `FAIL` counts as failed; for a CLI command that exits normally, only a `RESULT: FAIL` line does |
| `canceled` | 被 `CancelTask` 或 `/stop` 结束，或 agent 自己取消 / ended by `CancelTask` or `/stop`, or canceled by the agent itself |

`contextId` 相同的消息属于同一段对话，每条消息是一个新任务：

Messages with the same `contextId` belong to one conversation, and each message is a new task:

- ACP agent 记得前面的内容。会话已经结束时（闲置 15 分钟、超时、被取消、让出名额、agent 进程已退出，或 paihuo 重启过），paihuo 会另开一个，并在 `metadata.paihuo.note` 里说明它不记得之前的任务。
- An ACP agent remembers what came before. If its session is over (idle for 15 minutes, timed out, canceled, its slot given up, the agent process gone, or paihuo restarted), paihuo starts a new one and says in `metadata.paihuo.note` that it does not remember the earlier tasks.
- CLI 目标每次都重新开始，不记得前面的内容。
- A CLI target starts afresh each time and remembers nothing.
- 同一段对话一次只能有一个任务；还在运行时发来的消息会被拒绝（`-32004`）。
- A conversation has one task at a time. A message that comes while one is running is refused (`-32004`).

`params.metadata.paihuo` 可以带 `folder`、`run`、`report`，含义与 `/start` 相同。`folder` 和 `run` 只在开始新会话时有效。回答的 `metadata.paihuo` 里有结论行 `result`，以及可用于 `/show` 等接口的 `sid`。

`params.metadata.paihuo` may hold `folder`, `run` and `report`, with the same meaning as in `/start`. `folder` and `run` only count when a new session starts. In the answer, `metadata.paihuo` has the conclusion line as `result`, and the `sid` for `/show` and the other routes.

限制 / Limits:

- 只收发文字，不支持文件、流式输出和推送通知。
- Text only: no files, no streaming, no push notifications.
- 一个任务最多返回 100,000 个字符，超出时去掉开头。ACP agent 一轮写的内容只记录前 2 MB，后面的会丢失，包括 `RESULT:` 行。
- A task returns at most 100,000 characters. If there are more, the beginning is cut off. Of what an ACP agent writes in one turn, only the first 2 MB are recorded; the rest is lost, a `RESULT:` line included.
- 任务结束后才写出的内容（例如命令留下的后台进程的输出）不算在任务里。
- What is written after the end of a task, for example by a background process that a command leaves behind, is not part of the task.
- 用 `/start` 派的任务在 A2A 里看不到。反过来，A2A 派的任务在 `/sessions` 里能看到。
- Tasks started with `/start` cannot be seen through A2A. Tasks started through A2A do appear in `/sessions`.
- 4 个 ACP 名额都在忙，或被 `/start` 的会话占着时，新任务返回错误 `-32603`，内容是 `acp concurrency limit`；CLI 任务同样最多 4 个。
- If all 4 ACP slots are busy, or held by sessions from `/start`, a new task gets error `-32603` with `acp concurrency limit`. CLI tasks have a limit of 4 as well.
- paihuo 不识别重复的消息：同一条消息发两次，就是两条消息，可能运行两次。
- paihuo does not recognize repeated messages: one that is sent twice counts as two messages and may run twice.
- 被 `PAIHUO_KEEP_DAYS` 清理掉的任务，查询时返回 `-32001`（没有这个任务）。
- A task that `PAIHUO_KEEP_DAYS` has removed is unknown: `-32001`.

---

## ACP 配置 / ACP config

复制示例后按本机改：

Copy the example and edit it for this machine:

```bash
cp acp-targets.example.json acp-targets.json
```

`/start` 不带 `folder` 时，ACP 和 CLI 目标在 `workspace/` 里运行，不会在存放 `api-key.txt` 的目录里运行。要改某个项目的代码，就把 `folder` 设为项目目录，例如 `"folder": "~/code/app"`。哪些目录可以用，见上面的「允许的工作目录」。

Without `folder`, `/start` runs ACP and CLI targets in `workspace/`, not in the directory that holds `api-key.txt`. To work on the code of a project, set `folder` to its directory, for example `"folder": "~/code/app"`. `PAIHUO_FOLDERS`, described above, decides which directories can be used.

每项字段：`name`、`cmd`、`args`（字符串数组）、`permission`（`work` 或 `readonly`），以及可选的 `timeout`。`cmd` 和 `args` 里带 `/`、以 `.` 或 `~` 开头、或以 `.py` `.js` `.mjs` `.cjs` `.sh` 结尾的值，相对于 `paihuo.py` 所在目录解析；其他值原样传给 agent，如果是文件名，就相对于它的运行目录，所以请写成 `./agent.toml`。`/start` 的 `target` 写成 `acp:mock`、`acp:claude-acp`、`acp:codex-acp`。

Each entry has `name`, `cmd`, `args` (string array), `permission` (`work` or `readonly`), and an optional `timeout`. In `cmd` and `args`, a value that contains `/`, starts with `.` or `~`, or ends in `.py` `.js` `.mjs` `.cjs` `.sh` resolves against the directory that contains `paihuo.py`. Anything else is passed on unchanged, so a bare file name is relative to the folder the agent runs in: write `./agent.toml`. Start ACP with `target` set to `acp:mock`, `acp:claude-acp`, or `acp:codex-acp`.

`timeout` 是一轮的最长时间，单位为秒，取 1 到 86400 的整数，默认 600。它不改变 120 秒没有输出即失败的规则。值无效的条目会被跳过，与其他字段无效时一样。`/wait` 一次最多等 600 秒，任务更久时再调用一次即可。

`timeout` is the time limit for one turn in whole seconds, from 1 to 86400, 600 by default. It does not change the rule about 120 seconds without output. An entry with a bad value is skipped, as with any other bad field. One `/wait` call lasts at most 600 seconds; for a longer job, call it again.

`examples/mock_acp.py` 是无第三方依赖的 ACP v1 假 agent，用来自测权限往返和 `RESULT:` 行。

`examples/mock_acp.py` is a stdlib ACP v1 stub for permission round-trips and the `RESULT:` line.

---

## CLI 配置 / CLI config

复制示例后按本机改：

Copy the example and edit it for this machine:

```bash
cp cli-targets.example.json cli-targets.json
```

每项字段：`name`、`cmd`、`args`（字符串数组，用 `{prompt}` 占位）、`extract`（`last-line` 或 `json-field:<path>`），以及可选的 `timeout`（整个任务的秒数上限，取值规则同 ACP）。`/start` 的 `target` 写成 `cli:claude`、`cli:codex`、`cli:grok`、`cli:opencode`。进程以 argv 启动，不经过 shell；超过 `timeout`（默认 600 秒）后对进程组 SIGTERM/SIGKILL。stdout 直接写入 `logs/<sid>.md`，stderr 写入 `logs/<sid>.stderr.log`，registry 只存提取出的结论行。CLI 会话不能 `/send`。

Each entry has `name`, `cmd`, `args` (string array with a `{prompt}` placeholder), `extract` (`last-line` or `json-field:<path>`), and an optional `timeout` (the limit for the whole job, with the same values as for ACP). Start with `target` set to `cli:claude`, `cli:codex`, `cli:grok`, or `cli:opencode`. The process is spawned with argv and no shell; after `timeout` seconds (600 by default) the process group is killed. stdout goes straight to `logs/<sid>.md`, stderr to `logs/<sid>.stderr.log`, and the registry stores only the extracted conclusion. CLI sessions cannot `/send`.

运行中就能用 `/show` 查看已写出的输出，超时或 `/stop` 之后也会保留。命令自己缓冲输出或只在最后打印时，中途看不到内容；`codex exec` 就是这样，它的进度写在 `logs/<sid>.stderr.log`。日志文件打不开时，命令不会启动，会话记为 `failed`。

`/show` returns what has been written so far while the command runs, and the output is kept after a timeout or `/stop`. A command that buffers its output, or prints only at the end, shows nothing until then. `codex exec` is one of these; its progress is in `logs/<sid>.stderr.log`. If a log file cannot be opened, the command is not started and the session becomes `failed`.

命令退出后，paihuo 最多再等 1 秒，让它的子进程写完最后几行，然后结束会话。留在后台的子进程不会被结束，之后的输出仍可能写进日志，但不会改变结论。

When the command exits, paihuo waits up to 1 second for its child processes to write their last lines, then ends the session. Child processes left in the background are not ended; they may still write to the log, but that does not change the result.

prompt 以 `-` 开头、又放在参数最前面时，paihuo 会在前面补一个空格，免得 CLI 把它当成选项。`--prompt={prompt}` 这类参数不变。

If a prompt begins with `-` and comes first in its argument, paihuo puts a space in front so the CLI does not read it as an option. Arguments such as `--prompt={prompt}` stay as they are.

退出码不为 0 时，结果一定以 `FAIL` 开头。结论本身以 `FAIL` 开头就保留，否则记为 `FAIL exit <退出码>: <原因>`：原因取提取出的结论，没有结论就取 stderr 最后一个非空行，都没有就只写退出码。结果是一行，最多 300 字符。命令无法启动时记为 `FAIL cannot start: <系统错误>`。

If the exit code is not 0, the result always begins with `FAIL`. A conclusion that already begins with `FAIL` is kept. Otherwise the result is `FAIL exit <code>: <reason>`, where the reason is the extracted conclusion, else the last non-empty stderr line; with neither, only the code is given. It is one line of at most 300 characters. A command that cannot be started gives `FAIL cannot start: <system error>`.

### 支持的 CLI / Supported CLIs

示例配置里有下面几个。命令取自各自的 `--help`，都要先装好；除 OpenCode 外都要先登录。

These are in the example config. The commands come from each tool's `--help`. Install the tool first, and log in to it, except for OpenCode.

| `target` | 命令 / Command | 说明 / Notes |
| --- | --- | --- |
| `cli:claude` | `claude -p` | 等同 `--print` / same as `--print` |
| `cli:codex` | `codex exec` | 只在最后打印结论，进度在 stderr 日志 / prints only at the end; progress is in the stderr log |
| `cli:grok` | `grok -p` | 等同 `--single` / same as `--single` |
| `cli:opencode` | `opencode run` | 不登录时用它自带的免费模型。默认不询问就改文件、跑命令 / uses its own free model without a login. By default it edits files and runs commands without asking |

其他 CLI 只要能单次运行、把结果打印到 stdout，就可以照样加进 `cli-targets.json`。

Any other CLI that can run once and print its answer to stdout can be added to `cli-targets.json` in the same way.

---

## 权限两档 / Two permission tiers

ACP 的 `session/request_permission` 由 paihuo 按目标配置自动答复，不会弹出交互确认。

paihuo answers ACP `session/request_permission` from the target config. There is no interactive prompt.

| `permission` | 行为 / Behavior |
| --- | --- |
| `work` | 优先选 `allow_once`，否则 `allow_always`。agent 可按自身能力改文件、跑命令。 / Prefer `allow_once`, else `allow_always`. The agent may edit files and run commands if it can. |
| `readonly` | 优先选 `reject_once`，否则 `reject_always`。工具权限请求会被拒绝。 / Prefer `reject_once`, else `reject_always`. Tool permission requests are denied. |

`readonly` 不是沙箱：它只拒绝 agent 主动发来的权限请求。agent 不请求就写文件或跑命令时，paihuo 拦不住，所以还要在 agent 自己的设置里限制写入。

`readonly` is not a sandbox. It only denies the permission requests an agent sends. paihuo cannot stop an agent that writes files or runs commands without asking, so restrict writes in the agent's own settings too.

没有匹配选项时，结果为 `cancelled`。Island 目标的权限仍由 Island CLI 自己处理。

If no matching option exists, the outcome is `cancelled`. Island targets keep whatever permission model the Island CLI already uses.

---

## 安全边界 / Security boundary

- 只监听 `127.0.0.1`。不要改成对外地址，不要做端口映射到公网。
- Listen on `127.0.0.1` only. Do not bind a public address or publish the port to the internet.
- 密钥在 `api-key.txt`（权限 `0600`）。请求头使用 `Authorization: Bearer <key>`。不要把密钥提交进 git、写进 plist 或发到聊天。
- The key lives in `api-key.txt` (mode `0600`). Send `Authorization: Bearer <key>`. Do not commit the key, put it in a plist, or paste it into chat.
- 拿到密钥的 A2A 调用方与其他调用方权限相同：能用所有目标，也能看到和取消别人经 A2A 派的任务。只把密钥给你信任的 agent。
- An A2A caller with the key has the rights of any other caller: it can use every target, and see and cancel the A2A tasks of others. Give the key only to agents you trust.
- Agent Card 不用密钥：能连到端口的人，可以试出某个名字的 ACP / CLI 目标是否存在。它不含命令、参数和目录。
- Agent Cards need no key: whoever reaches the port can find out whether an ACP or CLI target of a given name exists. A card does not contain the command, its arguments or any folder.
- `registry.json`、`logs/`、`chrome-profile/`、运行日志含会话内容或浏览器状态，同样不要入仓。
- `registry.json`, `logs/`, `chrome-profile/`, and process logs contain session text or browser state. Keep them out of git.
- `grokbot:desktop` 和 `gemini:web` 只连接本机回环 CDP 端口，不读取登录凭据文件；不要把 Chrome 或桌面端调试端口暴露到非回环地址。
- `grokbot:desktop` and `gemini:web` connect only to loopback CDP ports and do not read login-state files; never expose remote debugging ports beyond loopback.
- ACP agent 和 CLI 以你的用户身份运行，能读到你能读的文件，包括 `api-key.txt`。不信任的不要接入。
- ACP agents and CLIs run as your user and can read what you can, `api-key.txt` included. Do not connect one you do not trust.
- `folder` 的检查和 `PAIHUO_FOLDERS` 只限制任务从哪个目录开始，不是沙箱：agent 和 CLI 启动后，仍能读写你有权限的其他文件。
- The `folder` check and `PAIHUO_FOLDERS` only limit where a task starts. They are not a sandbox: once started, an agent or CLI can still read and change other files that you can.
- Tailscale Serve 只适合作为 Tailnet 内的可选入口。禁止 Funnel，禁止把服务暴露到公网。
- Tailscale Serve is an optional tailnet-only front. Do not use Funnel, and do not expose the service publicly.
- `work` 档 ACP 目标能在本机执行写操作。只给信任的 agent 开 `work`。
- A `work` ACP target can make local writes. Grant `work` only to agents you trust.
- CLI 目标会按配置执行本机命令。只把信任的 CLI 写进 `cli-targets.json`。
- A CLI target runs the configured local command. Put only trusted CLIs in `cli-targets.json`.

---

## 测试 / Tests

只用标准库，不需要 Island，也不会启动真实的 agent。

Standard library only. The tests need no Island CLI and start no real agent.

```bash
python3 -m unittest discover -t . -s tests
```

冒烟测试会真正启动一份 `paihuo.py`，通过 `/start` 和 A2A 各派一个任务给 `examples/mock_acp.py`，几秒内完成。它在临时目录里用空闲端口运行，不影响正在用的 paihuo。

The smoke test starts a real copy of `paihuo.py` and sends two tasks to `examples/mock_acp.py`, one through `/start` and one through A2A; it takes a few seconds. It runs in a temporary folder on a free port and leaves your own paihuo alone.

```bash
python3 tests/smoke.py
```

---

## License

MIT。见 [LICENSE](LICENSE)。署名 Igloo。

MIT. See [LICENSE](LICENSE). Copyright Igloo.
