# paihuo

**English** | [简体中文](README_zh.md)

One local dispatch entry for the AI agents on your machine. Your primary agent sends a task over HTTP or MCP to Codex, Claude Code, Grok, OpenCode, or another machine, waits for it to finish, and gets back one `RESULT:` line while full logs stay on disk in `logs/`.

---

## Quick Start

Requires macOS or similar Unix and Python 3.9+ (standard library only). Listens on `127.0.0.1:8977` with both an HTTP API and native MCP Streamable HTTP (`/mcp`).

```bash
# 1. Install and start (defaults to ~/.paihuo, port 8977)
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash

# 2. See which agents on this machine are ready to use
paihuo scan

# 3. Print an MCP config snippet for Claude Code / Cursor
paihuo mcp-config --client claude-code

# 4. Or hand out a task right here, and wait for its conclusion
paihuo run cli:codex "Run the tests and tell me what fails"
```

The core loop takes four calls: `targets` → `start` → `wait` → `show(extract="result")`. The MCP endpoint exposes 18 tools total, matching the HTTP routes 1:1. Every route except `GET /health` and A2A Agent Cards expects `Authorization: Bearer <api-key.txt>`.

```bash
KEY=$(cat ~/.paihuo/api-key.txt)
curl -sS -X POST http://127.0.0.1:8977/mcp \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"targets","arguments":{}}}'
```

**Where it fits:** Delegate test runs, code reviews, or research tasks from your main agent to other CLI, ACP, or A2A agents—or to another machine (e.g. `tokyo/cli:codex`)—and bring back a one-line conclusion. Full details are below in both English and Chinese; for a concise Chinese overview, see [README_zh.md](README_zh.md).

---

## Supported Agents

Run `paihuo scan` to see which of these are ready on this machine. These agents ship with working entries in the example configs; install the CLI and sign in (or set an API key) before dispatching.

| Agent | Target ID | Transport | Notes |
| --- | --- | --- | --- |
| Claude Code | `cli:claude` | CLI (`claude -p`) | Read-only by default, can continue a conversation |
| Claude Code | `acp:claude-acp` | ACP (`@agentclientprotocol/claude-agent-acp`) | Multi-turn ACP session |
| Codex | `cli:codex` | CLI (`codex exec --json`) | Read-only by default, can continue a conversation |
| Codex | `acp:codex-acp` | ACP (`@agentclientprotocol/codex-acp`) | Multi-turn ACP session |
| CodeBuddy Code | `cli:codebuddy` | CLI (`codebuddy -p`) | Read-only by default, can continue a conversation |
| DeepSeek Harness | `cli:dsh` | CLI (`dsh headless --json`) | Read-only, API key, can continue a conversation |
| Grok CLI | `cli:grok` | CLI (`grok -p`) | Single turn |
| OpenCode | `cli:opencode` | CLI (`opencode run`) | Free built-in model, no login required |
| OpenCode 1.19.6 | `acp:<your-name>` | ACP (`opencode acp`) | Tested for session resume; add an entry to `acp-targets.json` |

**Through optional bridges and open protocols**

- **Vibe Island** (`island` bridge): optional; exposes whatever agents Island has installed on this machine (e.g. `auto-claude`, `auto-codex`, `antigravity-launch`, Hermes). Not required—see "Without Vibe Island".
- **A2A agents**: any A2A 1.0 / 0.3 endpoint can be added to `a2a-targets.json`; `a2a:hermes` is in the example config. Verified against servers built with the official `a2a-sdk` 1.4.1 and paihuo's own A2A server.
- **Hermes and Antigravity over ACP**: `acp:hermes` (`hermes acp`) and `acp:antigravity` (`agy acp`, 1.6.1+) are documented but not yet verified; see "Without Vibe Island".
- **Custom CLIs, plugins, and other machines**: any CLI that runs once and prints its answer to stdout, any plugin in `plugins/<name>/`, and any peer `paihuo` in `nodes.json` can be dispatched as `cli:`, `<plugin>:`, and `<node>/<target>`.

**Experimental CDP bridges** (optional, loopback debug port only, concurrency 1)

| Agent | Target ID | Notes |
| --- | --- | --- |
| Grok Bot desktop | `grokbot:desktop` | Multi-turn; starts the app with a debug port if needed |
| Gemini Web | `gemini:web` | `gemini.google.com`; multi-turn, downloads generated images |
| Doubao Work / Desktop | `doubao:desktop` | One-shot Q&A, unmaintained |

`acp:mock` is a stdlib ACP test stub for self-checks, not a real agent.

---

## Architecture & Target Tiers

Standard targets speak local CLIs or open protocols; experimental targets talk to third-party desktop/web UIs over local CDP and are optional.

| 层级 / Tier | 目标 / Target | 协议与机制 / Transport | 说明 / Notes |
| --- | --- | --- | --- |
| 核心 / 标准协议层 (Stable / Standard) | `cli:<name>` | 每轮 argv 启动（无 shell） | `cli-targets.json`；默认超时 600s，最多 4 路并发，部分目标支持 `resume` 续话（如 `claude`、`codex`） |
| 核心 / 标准协议层 (Stable / Standard) | `acp:<name>` | stdio JSON-RPC (ACP v1) | `acp-targets.json`；多轮会话，最多 4 路并发，空闲 15 分钟结束；agent 支持时，之后还能接着 `/send` |
| 核心 / 标准协议层 (Stable / Standard) | `a2a:<name>` | HTTP(S) JSON-RPC (A2A 1.0 / 0.3) | `a2a-targets.json`；同时支持作为 A2A 服务端（`/a2a/<target>/`）暴露 ACP/CLI 目标 |
| 核心 / 标准协议层 (Stable / Standard) | `<plugin>:<target>` | stdio JSON-RPC (ACP v1 子集) | `plugins.json` + `plugins/<name>/`；免改内核接入新目标 |
| 核心 / 标准协议层 (Stable / Standard) | `<node>/<target>` | HTTP(S) 单跳转发 | `nodes.json`；跨机调用其他 paihuo 实例，禁止二跳防环 |
| 核心 / 标准协议层 (Stable / Standard) | Island 目标 | `~/.vibe-island/bin/island --json` | Vibe Island 标准桥接；未安装或未打开时不影响其他目标 |
| 实验性目标 (Experimental) | `grokbot:desktop` | 本机回环 CDP (`9333`) | 依赖 Grok Bot 桌面端界面与调试端口，最多 1 路并发 |
| 实验性目标 (Experimental) | `gemini:web` | 本机 Chrome CDP (`9222`) | 依赖网页版界面与登录态，最多 1 路并发（含 `gemini_web_images.py`） |
| 实验性目标 (Experimental) | `doubao:desktop` | 本机回环 CDP (`9334`) | 依赖豆包工作/桌面端界面与调试端口，单轮一问一答，不保证长期维护 |

`/targets` 的每一行都带 `tier` 字段（`standard` 或 `experimental`），本机标准目标始终排在实验性目标之前。可通过环境变量 `PAIHUO_EXPERIMENTAL` 启停实验性目标（默认全部启用；设 `0`/`false`/`off`/`none` 全部关闭，或填逗号分隔的子集如 `gemini`）。单个实验性桥接在加载失败、探测抛错或探测超时（1.0s 上限，并行探测）时会被隔离，不影响服务启动、`/health` 或其他目标；故障信息仅在鉴权 `/targets` 的 `experimental` 字段与服务端 `stderr` 中输出，不从 `/health` 泄露。

Every row in `/targets` carries `"tier": "standard"` or `"tier": "experimental"`, with local standard targets always listed before local experimental targets. Control experimental adapters with `PAIHUO_EXPERIMENTAL` (default enabled; set `0`/`false`/`off`/`none` to disable all, or a comma-separated subset such as `gemini`). If an experimental bridge fails to load, crashes, or hangs during probing (1.0s shared parallel timeout), only that adapter is isolated—startup, `/health`, and all other targets continue normally, and fault reasons appear only in authenticated `/targets` (`"experimental"`) and server `stderr` (never in `/health`).

```
Client: HTTP API | MCP (POST /mcp) | A2A (/a2a/<target>/)
  |  Authorization: Bearer <api-key>
  v
paihuo  (127.0.0.1:8977)
  [Stable / Standard]
  |-- CLI targets      cli-targets.json   -> argv, no shell, 600s default
  |-- ACP targets      acp-targets.json   -> stdio JSON-RPC (mock_acp | claude-agent-acp | codex-acp)
  |-- A2A targets      a2a-targets.json   -> JSON-RPC over HTTP(S) (1.0 / 0.3)
  |-- Plugins          plugins.json       -> plugins/<name>/ stdio JSON-RPC (ACP subset)
  |-- Nodes (1-hop)    nodes.json         -> HTTP(S) API of peer paihuo (<node>/<target>, <node>/<sid>)
  |-- Island bridge    ~/.vibe-island/bin/island --json ...
  [Experimental — depends on upstream UI / debug port / login state]
  |-- grokbot:desktop  grokbot_desktop.py -> local CDP (1 concurrent)
  |-- gemini:web       gemini_web.py      -> local Chrome CDP (1 concurrent)
  |-- doubao:desktop   doubao_desktop.py  -> local CDP (unmaintained, 1 concurrent)
  [Local state]
  +-- api-key.txt | registry.json | logs/<sid>.md | logs/<sid>.<n>.md | logs/<sid>.stderr.log | workspace/
      chrome-profile/ (optional) | doubao-profile/ (optional)
```

`/start` 可带 `run`，之后用 `/wait?run=` 等这一批会话。ACP 会话空闲 15 分钟后结束，最多同时 4 路；agent 支持时，结束后还能接着 `/send`，见「ACP 配置」。CLI 目标每一轮是一个单独的进程，同时最多 4 个；输出边运行边写入 `logs/<sid>.md`，registry 只保留结论。A2A 目标最多同时运行 4 轮，空闲的会话不占名额，也不会被回收。

`/start` may include `run`; `/wait?run=` then waits for that batch. ACP sessions end after 15 idle minutes, and at most 4 run at once. If the agent can do it, `/send` goes on with one that has ended, see "ACP config". Every turn of a CLI target is a process of its own, at most 4 at once: stdout goes to `logs/<sid>.md` while it runs, and the registry keeps only the conclusion. At most 4 turns of A2A targets run at once; an idle A2A session takes no slot and does not expire.

ACP 一轮默认最长 10 分钟，可用目标的 `timeout` 调整；没有工具在运行时，连续 120 秒没有输出也算失败。paihuo 停止或重启后，没跑完的 ACP / CLI / A2A 会话记为 `failed`；空闲的 ACP 会话记为 `done`。A2A 会话、能接着说的 CLI 会话和能重新打开的 ACP 会话在重启后仍可以 `/send`，没跑完的那一轮不会自动重来。

An ACP turn may take 10 minutes, or the `timeout` of its target. It also fails after 120 seconds without output, unless a tool is running. When paihuo stops or restarts, unfinished ACP, CLI and A2A sessions become `failed`. Idle ACP sessions become `done`. A2A sessions, CLI sessions that can go on, and ACP sessions that can be opened again still accept `/send` after a restart; an unfinished turn is not repeated by itself.

---

## 安装 / Install

### 一键安装 / Quick Install

一条命令即可安装到 `~/.paihuo`、生成密钥和配置、启动本机服务并验证健康（默认端口 `8977`；重复运行不会覆盖已有密钥和配置，也保留你加进服务文件的变量）：

One command installs paihuo into `~/.paihuo`, creates the key and configs, starts the local service, and verifies health (default port `8977`; re-running preserves existing keys and configs, and the variables that you added to the service file):

```bash
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash
```

如果已经克隆了仓库，也可以在仓库目录直接运行；换端口时加上 `PAIHUO_PORT`：

If you already cloned the repository, run `bash install.sh` directly; pass `PAIHUO_PORT` to use another port:

```bash
bash install.sh
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | PAIHUO_PORT=8978 bash
```

安装完成后可以直接使用 `paihuo` 命令（若当前终端提示找不到命令，新开一个终端或按安装输出执行 `source`）：

After installation, use the `paihuo` command (open a new terminal or run the printed `source` line if your shell has not picked up `~/.local/bin` yet):

| 命令 / Command | 说明 / Notes |
| --- | --- |
| `paihuo setup` | 安装/初始化目录、配置、命令入口与本机服务（支持 `--no-start` / `--no-service` / `--no-path-edit` / `--refresh-targets`） / install or initialize directory, configs, wrapper, and service |
| `paihuo status` | 查看运行状态与已就绪目标 / show running status and ready targets |
| `paihuo doctor` | 逐项检查环境、配置、权限、服务健康并扫描全机目标状态 / check environment, configs, permissions, health, and target readiness |
| `paihuo scan` | 一键扫描全机可用目标（可用 / 缺登录 / 未安装等）与修复提示，支持 `--tier` / `--status` 筛选 / scan machine targets and readiness with fix hints |
| `paihuo targets` / `sessions` | 列出能派给谁、所有的活 / list what you can hand tasks to, and all sessions |
| `paihuo run` | 派活，等它做完，只打印结论，见「从命令行派活」 / hand out a task, wait for it and print only the conclusion, see "Dispatch from the command line" |
| `paihuo wait` / `show` / `send` / `cancel` | 接着等、看全文、接着说、停下一个活 / wait again, show the full text, go on with a conversation, stop a task |
| `paihuo mcp-config` | 按宿主（`claude-code` / `cursor` / `generic` / `all`）输出 MCP 配置片段（终端默认带本机 Bearer Token，`--mask` 脱敏；`--json` 默认占位符，`--include-token` 包含真实密钥） / print ready-to-use MCP config snippets |
| `paihuo start` / `stop` / `restart` | 启动、停止或重启服务 / start, stop, or restart the service |
| `paihuo serve` | 前台运行服务（支持 `--dir`、`--port`） / run server in the foreground |
| `paihuo server` | 看用的是哪个服务，或换成试用中的新版，见「试用新版服务」 / show which server is in use, or switch to the new one that is on trial, see "Try the new server" |
| `paihuo logs` | 查看最近日志（`-n/--lines` 指定行数，`--stdout` 看标准输出） / show recent logs |
| `paihuo key` | 查看脱敏密钥与调用示例（`--raw` 输出完整密钥） / show masked key and usage (`--raw` prints full key) |
| `paihuo init --refresh` | 追加新安装的命令行工具到 `cli-targets.json` / append newly detected CLIs |
| `paihuo check-plugin` | 自查插件清单与一轮协议交互（转发到 `paihuo.py --check-plugin`） / check a plugin manifest and one turn via `paihuo.py --check-plugin` |
| `paihuo uninstall` | 卸载服务和命令入口（加 `--purge` 一并删除数据目录） / remove service and wrapper (`--purge` deletes data) |

### 给 AI Agent / For AI Agents

AI Agent 可直接传入 `--json`（或环境变量 `PAIHUO_JSON=1`）获得单行、可解析、不含明文密钥的 JSON 输出。相关入口：[README_zh.md](README_zh.md)、[AGENTS.md](AGENTS.md)、[CLAUDE.md](CLAUDE.md)、[CONTRIBUTING.md](CONTRIBUTING.md)、[llms.txt](llms.txt) 和线协议规范 [SPEC.md](SPEC.md)。

AI Agents can pass `--json` (or set `PAIHUO_JSON=1`) to get single-line, machine-readable JSON output without printing raw secrets. Related entry docs: [README_zh.md](README_zh.md), [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md), [CONTRIBUTING.md](CONTRIBUTING.md), [llms.txt](llms.txt), and the wire protocol spec [SPEC.md](SPEC.md).

```bash
paihuo status --json || ~/.local/bin/paihuo status --json
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash -s -- --json
paihuo doctor --json
paihuo scan --json
paihuo mcp-config --client claude-code --json
```

所有 CLI 子命令（含 `check-plugin`、`serve`）均支持 `--json` / `PAIHUO_JSON=1`，输出单行 JSON（含 `ok`、`command`、`exit_code`）。退出码约定：`0` 成功，`1` 运行或检查失败，`2` 参数无效，`130` 用户中断；派活的命令另有 `3`、`4`，见下一节。

All CLI subcommands (including `check-plugin` and `serve`) support `--json` / `PAIHUO_JSON=1` and emit single-line JSON with `ok`, `command`, and `exit_code`. Exit codes: `0` success, `1` operational/check error, `2` invalid arguments, `130` interrupted; the dispatch commands also use `3` and `4`, see the next section.

关键字段 / Key fields：`ok`、`exit_code`、`code`、`http_url`、`mcp_url`、`key_path`、`bin_path`、`in_path`、`target_ids`、`targets_by_tier`（`status` / `doctor`）、`service_mode`、`service_fallback`、`service_note`、`hints`。若 `in_path` 为 `false`，请直接调用 `bin_path`；遇到 `port_in_use_by_other_paihuo` 时，先询问用户是否复用现有服务或改用返回的 `suggested_port`。

### 从命令行派活 / Dispatch from the command line

```bash
# 能派给谁 / what you can hand tasks to
paihuo targets
# 等它做完，只打印结论 / waits, prints only the conclusion
paihuo run cli:codex "跑一遍测试，告诉我哪些失败"
# 每个目标一行 / one line for each target
paihuo run cli:claude cli:codex "Review this repo"
# 任务从标准输入读 / the task from standard input
paihuo run cli:codex - < task.md
# 最多等 60 秒；任务不会停 / wait 60 s at most; the task goes on
paihuo run cli:codex "..." --timeout 60
# 接着等 / wait again
paihuo wait <sid>
# 看全文 / the full text
paihuo show <sid>
# 接着说 / go on with the conversation
paihuo send <sid> "再检查一遍 README"
# 所有的活 / all sessions
paihuo sessions
# 停下这个活 / stop this task
paihuo cancel <sid>
```

- 标准输出上只有结论，进度和说明在标准错误上。`sid` 写前面一段就行，例如 `cli-9e3b330c`。`--no-wait` 不等结果，只打印 `sid`；几个目标时打印一个 `run-…`，`wait` 和 `cancel` 都认它。只有一个目标而它要排队时，轮到它才有 `sid`，所以最多要等 60 秒。
- 任务默认在你现在所在的目录里做，要换就用 `--folder`。在用户目录或 `/` 里时，用 paihuo 的 `workspace/`。这和 HTTP、MCP 不同：那里不写 `folder` 就是 `workspace/`。目标在别的机器上时，不会带上你的目录。
- 退出码：`0` 都做完了，`1` 有任务失败，或对方在等你回答，`2` 命令写错了，`3` 服务没运行或连不上，`4` 还没有结论，再 `wait` 一次，不要重新派（时间到了，任务还没做完；或者已经结束，但结论没取到），`130` 按了 Ctrl-C，任务会继续。
- 一次最多同时做 4 个，其余排队。排在别的命令后面时，最多等 60 秒，还轮不到就算失败。`cancel run-…` 停下一批时，排队的活要等轮到它才能停：可能要等满这 60 秒，很快的那种也可能已经做完。
- paihuo 重启之后，`wait run-…` 还能用，只是不一定按原来的顺序。那时还没开始的活就没有了：退出码是 `1`，要重新派。

- Only the conclusion goes to standard output; progress and explanations go to standard error. The beginning of a `sid` is enough, such as `cli-9e3b330c`. `--no-wait` prints the `sid` and does not wait; with several targets it prints one `run-…`, which `wait` and `cancel` take as well. A single target that has to wait in line gets its `sid` only when its turn comes, so this may take up to 60 seconds.
- A task runs in the directory you are in; `--folder` names another one. From your home directory and from `/`, it is the `workspace/` of paihuo. HTTP and MCP differ: there, no `folder` always means `workspace/`. A target on another machine never gets your directory.
- Exit codes: `0` all done, `1` a task failed or asks you something, `2` wrong command, `3` the service is not running or cannot be reached, `4` no conclusion yet, so `wait` again and do not hand the task out again (the time is up and it is not finished, or it has ended but its conclusion could not be fetched), `130` Ctrl-C, and the tasks go on.
- At most 4 tasks of one command run at once; the others wait in line. Behind the tasks of other commands, a task waits 60 seconds at most and then fails. `cancel run-…` can stop one that waits only when its turn comes: that may take these 60 seconds, and a quick one may be done by then.
- After a restart of paihuo, `wait run-…` still works, but maybe not in the same order. Tasks that had not begun are lost: the exit code is `1`, and you have to hand them out again.

### 手动安装 / Manual Install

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

Island 会话需要已安装 Vibe Island CLI。不用 Island 时，配好要用的那类目标即可（`acp-targets.json`、`cli-targets.json`、`a2a-targets.json`、`plugins.json`）：没装 Island 时，`/sessions`、`/pending`、`/targets` 只返回本地部分（ACP、CLI、A2A、`grokbot:desktop`、`gemini:web`、`doubao:desktop`、插件），并带 `"island": "missing"`。Island 装了、命令却失败或 60 秒没有回应时，paihuo 会看 Vibe Island 应用有没有打开（只有 macOS 上能看）。没有打开就带 `"island": "not_running"` 和 `hint`：这不是故障，打开 Vibe Island 就能用，其他目标不受影响。应用开着，或者查不出来时，带 `"island": "error"`；如果是 60 秒没有回应，就返回 504。原因都在 `stderr`。

Island sessions need the Vibe Island CLI. Without Island, set up just the kind of target you use (`acp-targets.json`, `cli-targets.json`, `a2a-targets.json` or `plugins.json`): `/sessions`, `/pending` and `/targets` then return the local part (ACP, CLI, A2A, `grokbot:desktop`, `gemini:web`, `doubao:desktop`, plugins) and add `"island": "missing"`. If Island is installed but its command fails or does not answer within 60 seconds, paihuo looks whether the Vibe Island app is open (it can tell on macOS only). If it is not open, they add `"island": "not_running"` and `hint`: that is not a fault, open Vibe Island to use its targets; all others work. If the app is open, or if that cannot be found out, they add `"island": "error"`, or return 504 if there was no answer within 60 seconds. The reason is always in `stderr`.

用 `npx` 的 ACP 目标首次启动要先下载，可能超过 30 秒的启动时限。先在终端里手动跑一次即可。

ACP targets that use `npx` download on first use, which can exceed the 30-second start limit. Run the command once in a terminal first.

默认端口是 8977，可用环境变量 `PAIHUO_PORT` 改成 1 到 65535 之间的值；值无效时不会启动。监听地址固定为 `127.0.0.1`。用 `paihuo` 命令时，用 `--port` 换端口，例如 `paihuo restart --port 9000`，它会记住；你直接写进服务文件的 `PAIHUO_PORT` 会被它改回。只有自己用 `launchctl` 或 `systemctl` 管理手写的服务文件时，才在那里加这个变量。

The default port is 8977. Set the environment variable `PAIHUO_PORT` to use another one, from 1 to 65535; paihuo does not start with a bad value. The address is always `127.0.0.1`. With the `paihuo` command, change the port with `--port`, such as `paihuo restart --port 9000`; it remembers the port, and sets back a `PAIHUO_PORT` that you write into the service file. Add the variable there only if you wrote that file yourself and manage it with `launchctl` or `systemctl`.

```bash
PAIHUO_PORT=9000 python3 paihuo.py
```

一个目录只能运行一个 paihuo。需要同时运行两个时，给第二个单独一份目录，并用不同的端口。

Only one paihuo can run in a folder. To run two at once, give the second one its own copy of the folder and another port.

### launchd（可选 / optional）

`install.sh` 和 `paihuo setup` 会写好并加载这个文件。要自己写，就把路径换成你的用户目录和仓库位置。不要把真实密钥写进 plist。

`install.sh` and `paihuo setup` write and load this file for you. To write it yourself, replace the paths with your home directory and checkout. Do not put the API key in the plist.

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

`paihuo start`、`restart` 和 `setup`（再次运行 `install.sh` 也一样）会更新这个文件，不管它是谁写的：

- **你加的都保留。** `EnvironmentVariables` 里的其他变量，还有其他项目，例如 `ProcessType`、`SoftResourceLimits`，以及你改过的 `KeepAlive` 和 `RunAtLoad`。加好以后运行 `paihuo restart`，它们就生效。
- **paihuo 自己管的每次重写。** `Label`、`ProgramArguments`、`WorkingDirectory`、两个日志路径，以及变量 `HOME`、`PATH` 和 `PAIHUO_PORT`；`Program` 和 `Disabled` 会去掉。`PATH` 来自运行命令的那个终端，再加上几个常用目录：要让 paihuo 找到别的目录里的命令，就在 `PATH` 里有它的终端运行 `paihuo restart`。
- **你改过的东西被换掉时会告诉你。** 命令列出它们的名字（不显示变量的值），并把原文件存到安装目录，名字后面加 `.bak`，只有你能读。文件里的注释重写后也没有了，同样会提示。`--json` 时在 `service_note` 里。以前的版本没有记下它写的 `PATH`，所以升级后第一次重写时，只有 `PATH` 少了现在还存在的目录才会提示。
- **读不懂或不能改写的文件不会动。** 命令报错 `service_file_unreadable` 或 `service_file_unwritable`，正在运行的服务继续运行。
- **paihuo 写的文件只有你能读。** 以前的版本写的文件别人也能读：往里面加令牌之前，先对它运行 `chmod 600`。
- `paihuo uninstall` 会删除这个文件，连同你加的变量。它读不懂或不能删除的文件会留下，安装目录里的 `.bak` 副本也会留下，命令会列出来；加 `--purge` 时副本也删除。

`paihuo start`, `restart` and `setup` (so also `install.sh` when you run it again) update this file, whoever wrote it:

- **What you added stays.** The other variables in `EnvironmentVariables`, and other keys, such as `ProcessType` or `SoftResourceLimits`, also a `KeepAlive` or `RunAtLoad` that you changed. Run `paihuo restart` after adding them, and they take effect.
- **What paihuo controls is written anew each time.** `Label`, `ProgramArguments`, `WorkingDirectory`, the two log paths, and the variables `HOME`, `PATH` and `PAIHUO_PORT`; `Program` and `Disabled` are removed. `PATH` comes from the terminal in which you run the command, plus some usual directories: for commands in another directory, run `paihuo restart` in a terminal that has it in its `PATH`.
- **It tells you when it replaces something that you changed.** The command names the settings (never the value of a variable) and saves the old file in the install folder, with `.bak` after its name, for you only. Comments in the file are lost too when it is rewritten, and it says so. With `--json` this is in `service_note`. Earlier versions did not record the `PATH` that they wrote, so the first time after an upgrade it mentions `PATH` only if directories that still exist are lost.
- **A file that it cannot read or replace is left alone.** The command fails with `service_file_unreadable` or `service_file_unwritable`, and a running service goes on.
- **Only you can read a file that paihuo wrote.** Others can read one from an earlier version: run `chmod 600` on it before you add a token.
- `paihuo uninstall` deletes the file, together with the variables that you added. A file that it cannot read or delete stays, and so do the `.bak` copies in the install folder; the command names them. With `--purge` the copies are deleted too.

### systemd（Linux，可选 / optional）

在 Linux 上可以作为用户服务运行，不需要 root。把路径换成你的仓库位置（`%h` 是你的用户目录），`PATH` 里要有各个 agent 命令所在的目录。不要把真实密钥写进这个文件。

On Linux it can run as a user service, without root. Replace the path with your checkout (`%h` is your home directory). `PATH` has to include the directories of the agent commands. Do not put the API key in this file.

`~/.config/systemd/user/paihuo.service`:

```ini
[Unit]
Description=paihuo

[Service]
ExecStart=/usr/bin/python3 %h/Projects/paihuo/paihuo.py
WorkingDirectory=%h/Projects/paihuo
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
Restart=always
RestartSec=5
KillMode=mixed

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now paihuo
systemctl --user status paihuo
# 日志 / log:
journalctl --user -u paihuo
# 没有登录时也运行 / keep it running while you are not logged in:
loginctl enable-linger
```

`KillMode=mixed` 让 paihuo 在停止时自己结束它的任务，并记下结果。下文说「加进 plist 的 `EnvironmentVariables`」的变量，在这里各写一行，例如 `Environment=PAIHUO_KEEP_DAYS=30`，再执行 `paihuo restart`；不用 `paihuo` 命令时，执行 `systemctl --user daemon-reload` 和 `systemctl --user restart paihuo`。

`paihuo start`、`restart` 和 `setup` 对这个文件的规则和上面的 plist 一样：你加的行（例如 `Environment=`、`EnvironmentFile=`、`MemoryMax=`）、改过的 `Restart` 和注释都保留；`ExecStart`、`WorkingDirectory` 以及变量 `PATH` 和 `PAIHUO_PORT` 每次重写。

`KillMode=mixed` lets paihuo end its own tasks when it stops, and record how they ended. Where the text below says to add a variable to `EnvironmentVariables` in the plist, add a line here instead, such as `Environment=PAIHUO_KEEP_DAYS=30`. Then run `paihuo restart` or, without the `paihuo` command, `systemctl --user daemon-reload` and `systemctl --user restart paihuo`.

`paihuo start`, `restart` and `setup` treat this file like the plist above: the lines that you added (such as `Environment=`, `EnvironmentFile=` or `MemoryMax=`), a `Restart` that you changed, and comments stay; `ExecStart`, `WorkingDirectory` and the variables `PATH` and `PAIHUO_PORT` are written anew each time.

### 试用新版服务 / Try the new server

**这是试用，还没写完。不运行下面的命令，什么都不会变。** paihuo 的服务正在用 TypeScript 重写，代码在 [`ts/`](ts/README.md)。`paihuo` 命令还是原来的 Python 版，两种服务它都能管。

- **新在哪里：** 服务自带 Node，不用另外安装；派活的方式不变，别的机器和 Vibe Island 也照样能派。多了一件事：把一段对话的原文写成文件（`POST /transcript`，见 [ts/README.md](ts/README.md)），只是别的机器上和 Vibe Island 里的对话还不行。
- **对你有什么不同：** 还不能派给 `grokbot:desktop`、`gemini:web` 和 `doubao:desktop`，它们会改成插件。换的时候如果 paihuo 在运行，会列出你少了哪些目标。它只在启动时读一次 `registry.json`，所以运行时不要手工改这个文件。它占大约 120 MB 磁盘。macOS 可能会再问一次能不能访问某些目录，因为运行的是另一个程序。其余的小差别也在 [ts/README.md](ts/README.md) 里。
- **从哪里来：** 现在还没有可以下载的压缩包，要自己做，见 [ts/README.md](ts/README.md) 的「打包」。

**This is a trial, and it is not finished. As long as you do not run the commands below, nothing changes.** The server of paihuo is being written anew in TypeScript, in [`ts/`](ts/README.md). The command `paihuo` is still the Python one, and it works with both servers.

- **What is new:** the server brings its own Node, so there is nothing else to install, and you hand out tasks as before, also to other machines and to Vibe Island. It can do one thing more: write the original text of a conversation into a file (`POST /transcript`, see [ts/README.md](ts/README.md)), but not yet of one on another machine or in Vibe Island.
- **What differs for you:** it cannot yet hand out tasks to `grokbot:desktop`, `gemini:web` and `doubao:desktop`, which are to become plugins; if paihuo runs when you switch, the command names the targets that you lose. It reads `registry.json` only when it starts, so do not edit that file while it runs. It needs about 120 MB on the disk. macOS may ask once more whether it may open some folders, because this is another program. The smaller differences are in [ts/README.md](ts/README.md) too.
- **Where to get it:** there is no archive to download yet. You make it yourself, see "Make the packages" in [ts/README.md](ts/README.md).

```bash
# 换成新版 / switch to the new server
paihuo server ts ts/dist/paihuo-darwin-arm64.tar.xz
# 看用的是哪个 / see which one is in use
paihuo server
# 换回来 / go back
paihuo server python
# 再换过去，不用再写压缩包 / once more, now without the archive
paihuo server ts
```

- **换的时候：** 先检查压缩包：是不是给这台电脑的，完不完整，能不能启动；旁边的 `SHA256SUMS` 里有它，就核对。然后服务重启，正在做的任务会停下，命令会说有几个。端口、服务名、你加进服务文件的变量、密钥、配置和会话都不变。另一个服务没有起来，或者你按了 Ctrl-C，会自动恢复原样；没有起来时会说明原因。在终端里用 `paihuo serve` 或 `python3 paihuo.py` 启动的服务，这个命令停不了，请先在那个终端里结束它。
- **换了以后：** `paihuo start`、`restart` 和再次运行 `install.sh` 都沿用你的选择。新版在安装目录的 `app/` 里，Python 版的文件一个也没有动。`install.sh` 不更新 `app/`：要更新，就用新的压缩包再运行一次 `paihuo server ts`。如果 `app/` 坏了、被删了，或者新版起不来，这些命令会改为启动 Python 版，并告诉你。登录时是系统自己启动服务，没有这一步：如果登录后 paihuo 没有运行，执行 `paihuo start`。
- **会话记录：** 两个版本读写同一个 `registry.json`，所以换来换去，会话都在。第一次换之前，它会另存为 `registry.json.before-ts`，只有你能读；用不着了可以删掉。
- **发现问题：** 先换回来，再到 [Issues](https://github.com/Igloo302/paihuo/issues) 告诉我们，附上 `paihuo server --json` 的输出和 `paihuo logs` 里相关的几行。发之前看一眼，里面可能有你的目录名。

- **During the switch:** first it checks the archive: whether it is for this computer, complete, and starts; if a `SHA256SUMS` next to it lists the archive, the sum has to be right. Then the service restarts. Tasks that are at work end, and the command says how many. The port, the name of the service, the variables that you added to the service file, the key, the configs and the sessions stay. If the other server does not start, or if you press Ctrl-C, everything is put back as it was; if it did not start, you are told why. The command cannot stop a server that you have started in a terminal with `paihuo serve` or `python3 paihuo.py`: end that one there first.
- **After it:** `paihuo start`, `restart` and `install.sh` when you run it again keep your choice. The new server is in `app/` in the install folder, and no file of the Python version was touched. `install.sh` does not update `app/`: for that, run `paihuo server ts` again with a new archive. If `app/` is broken or gone, or if the new server does not start, these commands start the Python version and tell you. When you log in, the system starts the service by itself, without that: if paihuo is not running then, run `paihuo start`.
- **Sessions:** both versions read and write the same `registry.json`, so your sessions are there whichever way you switch. Before the first switch, it is copied to `registry.json.before-ts`, for you only; delete the copy when you do not need it any more.
- **If something is wrong:** go back first, then tell us in the [issues](https://github.com/Igloo302/paihuo/issues), with the output of `paihuo server --json` and the lines of `paihuo logs` that belong to it. Look at them before you send them: the names of your folders may be in there.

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

要让另一台机器上的 paihuo 使用这一台，见「多台机器」。

To let the paihuo of another machine use this one, see "Several machines".

### 清理旧会话（可选 / optional）

默认保留全部本地会话（ACP / CLI / A2A / `grokbot:desktop` / `gemini:web` / `doubao:desktop`）的记录和日志。设置环境变量 `PAIHUO_KEEP_DAYS`（整数天，`0` 或不设表示全部保留）后，paihuo 在启动时和之后大约每小时清理一次：已结束、且最后活动早于这个天数的本地会话（包括已归档的），会从 `registry.json` 和所属的 `run` 里删除，`logs/<sid>.md`、`logs/<sid>.stderr.log`、经 A2A 入口启动的会话的 `logs/<sid>.<n>.md`、插件返回的文件所在的 `logs/files/<sid>/`，以及 `gemini:web` 默认保存图片的 `logs/images/<sid>/` 一并删除，无法恢复（用 `GEMINI_IMAGES_DIR` 指定的自定义目录不会被删除）。最后活动取启动时间和前两个日志文件修改时间中最晚的一个。A2A 目标、能接着说的 CLI 目标、`grokbot:desktop` 和 `gemini:web` 的会话，以及能重新打开的 ACP 会话，只要没有在运行，就算已结束，虽然还可以 `/send`。

By default every local session (ACP, CLI, A2A, `grokbot:desktop`, `gemini:web`, `doubao:desktop`) and its logs are kept. Set the environment variable `PAIHUO_KEEP_DAYS` (whole days; `0` or unset keeps everything) and paihuo cleans up at start and about once an hour. Local sessions that are over, archived ones included, and whose last activity is older than that are removed from `registry.json` and from their `run`, and `logs/<sid>.md`, `logs/<sid>.stderr.log`, the `logs/<sid>.<n>.md` of sessions that came in through the A2A server, the directory `logs/files/<sid>/` with the files that a plugin handed back, and the default `gemini:web` image directory `logs/images/<sid>/` are deleted for good (a custom directory set via `GEMINI_IMAGES_DIR` is left alone). Last activity is the start time or the last change of either of the first two log files, whichever is latest. A session of an A2A target, of a CLI target that can go on, of `grokbot:desktop` or of `gemini:web`, and an ACP session that can be opened again, counts as over whenever no turn is running, although it could still take a `/send`.

```bash
PAIHUO_KEEP_DAYS=30 python3 paihuo.py
```

用 launchd 时，把它加进 plist 的 `EnvironmentVariables`。值不是整数天时，paihuo 报错并拒绝启动。运行中的会话、Island 会话和 `logs/` 里的其他文件不会被清理。清理之后，`/show`、`/wait`、`/send` 用这个 `sid` 返回 404；`run` 里的会话全部清理后，`/wait?run=` 也返回 404。日志删不掉时，会话记录保留，下次再试。派给别的机器的会话，这里只有一条记录，从派出算起超过这个天数就删除；那台机器保留自己的会话，按它自己的设置清理。

With launchd, add it to `EnvironmentVariables` in the plist. paihuo refuses to start if the value is not a whole number of days. Running sessions, Island sessions and other files in `logs/` are never removed. Afterwards `/show`, `/wait` and `/send` return 404 for that `sid`, and `/wait?run=` does too once every session of the run is gone. If a log cannot be deleted, the session stays listed and is tried again next time. Of a session on another machine there is only a note here. It is removed when the start is older than that many days; the other machine keeps its session and cleans up by its own setting.

### 允许的工作目录（可选 / optional）

`/start` 的 `folder` 指定 ACP / CLI 任务在哪个目录里运行，用得上 `folder` 的插件也一样。默认只能用你的用户目录里的目录，但用户目录本身、其中第一层的隐藏目录（如 `~/.ssh`、`~/.config`）和 `~/Library`，连同它们下面的目录，都会被拒绝，因为里面有各种凭据。paihuo 自己的 `workspace/` 和它下面的目录总是可以用，所以在那里干活的 agent 也能用 `paihuo run` 再派活。

The `folder` of `/start` is the directory an ACP or CLI task runs in, or one with a plugin that uses `folder`. By default it has to be inside your home directory. The home directory itself is refused, and so are hidden directories directly in it (such as `~/.ssh` and `~/.config`), `~/Library`, and everything below them, because they hold credentials. The `workspace/` of paihuo and what is below it can always be used, so an agent that works there can give tasks to others with `paihuo run`.

要用别的目录，设置环境变量 `PAIHUO_FOLDERS`，多个目录用 `:` 隔开，每个写绝对路径或以 `~` 开头。列出的目录和它下面的所有目录都可以用，包括隐藏目录。设置后默认范围不再生效，用户目录里要用的也得列出来。

To use other directories, set the environment variable `PAIHUO_FOLDERS`. Separate them with `:`; each one is an absolute path or begins with `~`. A listed directory can be used, and so can everything below it, hidden directories included. The list replaces the default, so also list what you need from your home directory.

```bash
PAIHUO_FOLDERS=~/code:/Volumes/Work python3 paihuo.py
```

用 launchd 时，把它加进 plist 的 `EnvironmentVariables`。有一项是相对路径、是空的或不是现有目录时，paihuo 报错并拒绝启动。

With launchd, add it to `EnvironmentVariables` in the plist. paihuo refuses to start if an entry is relative, empty or not an existing directory.

无论怎么设置，`paihuo.py` 所在的目录、它里面的一切和它的各级上级目录始终会被拒绝，因为 `api-key.txt`、`registry.json` 和 `logs/` 在那里；只有 `workspace/` 和它下面的目录不受这条限制。所以 paihuo 放在 `~/code/paihuo` 时，`folder` 不能是 `~/code`，但可以是 `~/code/app`。`GEMINI_CHROME_PROFILE` 指定的 Chrome profile 目录同样如此：它本身、里面的一切和各级上级目录都会被拒绝，因为里面有登录状态。符号链接按它指向的真实目录判断，任务也在真实目录里运行。

Whatever you set, the directory that holds `paihuo.py`, everything in it and every directory above it are refused, because `api-key.txt`, `registry.json` and `logs/` are there. Only `workspace/` and what is below it are exempt from this rule. So with paihuo in `~/code/paihuo`, `folder` cannot be `~/code`, but it can be `~/code/app`. The same goes for a Chrome profile set with `GEMINI_CHROME_PROFILE`: the directory, everything in it and every directory above it are refused, because it holds a login. A symbolic link counts as the real directory it leads to, and the task runs in that real directory.

---

## API

除 `/health` 和 A2A 的 Agent Card 外均需 Bearer。JSON 请求体。默认超时 60 秒；重新打开 ACP 会话的 `/send` 最多 75 秒；派给别的机器的请求是 90 秒，见「多台机器」。

All routes except `/health` and the A2A Agent Cards need the Bearer key. POST bodies are JSON. Default timeout is 60 seconds, 75 for a `/send` that opens an ACP session again, and 90 for requests that go to another machine, see "Several machines".

| 方法 | 路径 | 说明 / Notes |
| --- | --- | --- |
| GET | `/health` | 无鉴权，返回版本号和各类目标的数量 / no auth, returns the version and the number of targets of each kind |
| GET | `/sessions` | Island、ACP、CLI、A2A 的会话合成一张列表，新的在前；字段见下文。之后是各节点的会话，见「多台机器」 / Island, ACP, CLI and A2A sessions in one list, newest first; see below for the fields. The sessions of the nodes follow, see "Several machines" |
| GET | `/pending` | `attention` 非空的会话，顺序和字段同 `/sessions` / sessions with non-empty `attention`, with the order and fields of `/sessions` |
| GET | `/usage` | Island `usage` |
| GET | `/earlier?limit=` | 默认 20，最大 50 / default 20, max 50 |
| GET | `/find?q=&timeout=` | 搜索，`q` 必填；默认 30s，最大 600s / search, `q` required; default 30s, max 600s |
| GET | `/wait?sid=` 或 `sids=` 或 `run=` `&timeout=&summary=` | 等到 `waiting_for_input` / `done` / `failed`；默认 120s，最大 600s。支持 `?sids=a,b` 或重复 `?sid=a&sid=b` 并行等齐多路（故障与超时自动隔离，返回 `counts` 与 `summary`）。传统 `?run=` 默认保持原格式不变，传 `summary=true` 或批派 `run` 返回多路收敛摘要；未知的 `run` 返回 404；同一次请求里连续 15s 在 Island 找不到的会话记为 `missing`。`run` / `sids` 可以同时包含本机和各节点的会话。每个会话都带耗时和退出码，见下文 / default 120s, max 600s. Supports `?sids=a,b` or repeated `?sid=a&sid=b` for parallel fan-in with failure/timeout isolation, `counts`, and `summary`. Legacy `?run=` keeps its existing format unless `summary=true` or created by batch `start`. An unknown `run` is 404; a session Island has not listed for 15s within one request is `missing`. A `run` or `sids` call may mix local and peer-node sessions. Every session comes with its duration and exit code, see below |
| GET | `/targets` | Island 目标 + `acp:<name>` + `cli:<name>` + `a2a:<name>` + `<plugin>:<target>`（见「插件」），之后是实验性目标 `grokbot:desktop` / `gemini:web` / `doubao:desktop`（只在本机找得到对应的应用或浏览器、且未禁用时列出，见「实验性桥接目标」），最后是各节点的 `<node>/<target>`；每行带 `"tier": "standard" \| "experimental"`，实验性适配器异常时附带 `experimental` 字段 / standard local targets first (`island`, `acp`, `cli`, `a2a`, plugins), then the experimental bridges whose app or browser is found on this computer and that are not switched off, then `<node>/<target>` of each node; each row includes `"tier": "standard" \| "experimental"`, and experimental adapter faults appear under `experimental` |
| GET | `/show?sid=&limit=&offset=&extract=result` | 会话内容；`extract=result` 取最后一行 `RESULT:`。ACP、CLI 和 A2A 会话只含最近一轮。CLI 会话运行中返回已写出的输出，`extract=result` 要等命令结束；能接着说、又输出 JSON 的 CLI 目标只给其中的文字，见「CLI 配置」；A2A 会话运行中返回对方到目前为止给出的文字。ACP / CLI / A2A 的 `limit` 按行计，`0` 不返回条目。响应带耗时和退出码，见下文 / session content; `extract=result` returns the last `RESULT:` line. ACP, CLI and A2A sessions hold only the latest turn. A running CLI session returns what it has written so far; `extract=result` has to wait for its end. For a CLI target that can go on and writes JSON, only the words in it are shown, see "CLI config". A running A2A session returns the text that the remote agent has given so far. For ACP / CLI / A2A, `limit` counts lines; `0` returns none. The response has the duration and the exit code, see below |
| GET | `/tasks?pending=` | Island `tasks` |
| GET | `/inbox?limit=` | Island `inbox` |
| POST | `/start` | `target`, `text`；可选 `folder` `model` `effort` `run` `report`。也支持批派 `tasks`（与 `target` 互斥，最多 32 路），可选 `max_concurrent`（默认 4，最大 16）、`task_timeout`、`wait`、`timeout`，内置并发上限、429 排队背压与单路失败/超时隔离。`acp:<name>` 走 ACP，`cli:<name>` 走 headless CLI，`a2a:<name>` 走 A2A；这三类不支持 `model` `effort`，A2A 也不支持 `folder`，用了会列在响应的 `ignored` 里。`grokbot:desktop` 用 `model` 指定 bot 名称或 ID，不支持 `folder` `effort`；`gemini:web` 和 `doubao:desktop` 不支持 `folder` `model` `effort`（均列在 `ignored` 里）。`<plugin>:<target>` 支持哪些由插件声明，其余列在 `ignored` 里。ACP / CLI 和用得上它的插件，`folder` 是运行目录，写绝对路径或以 `~` 开头；相对路径返回 400；不允许的目录返回 403，不管它存不存在；允许但不存在的返回 400。Island 的 `folder` 原样传给 Island CLI。`<node>/<target>` 在那台机器上运行，除 `run` 外的字段原样发过去，由它检查 / Also accepts batch `tasks` (mutually exclusive with `target`, up to 32 items) with optional `max_concurrent` (default 4, max 16), `task_timeout`, `wait`, and `timeout`, adding concurrency capping, 429 backpressure queuing, and per-branch failure/timeout isolation. ACP, CLI and A2A targets do not support `model` and `effort`, and A2A targets do not support `folder`; the response lists them in `ignored`. `grokbot:desktop` uses `model` to select a bot by name or id and ignores `folder`/`effort`; `gemini:web` and `doubao:desktop` ignore `folder`/`model`/`effort`. A plugin declares which of them its targets use; the rest is in `ignored`. For ACP, CLI and plugins that use it, `folder` is the directory to run in: an absolute path, or one that begins with `~`. A relative path is 400. A directory that is not allowed is 403, whether it exists or not; an allowed one that is missing is 400. For Island, `folder` goes to the Island CLI unchanged. `<node>/<target>` runs on that machine: all fields but `run` go there unchanged and are checked there |
| POST | `/send` | `sid`, `text`；Island 可选 `steer`。没有写 `resume` 的 CLI 目标（见「CLI 配置」）和 `doubao:desktop` 的会话返回 400（仅一问一答），声明了只做一轮的插件也是，其他都支持。已结束的 ACP 会话会重新打开，agent 不支持时返回 410，见「ACP 配置」。已归档的 ACP / CLI / `grokbot:desktop` / `gemini:web` 会话返回 410，用 `/open` 打开过的 CLI 会话也是。A2A 会话继续同一段对话，对方有提问时就是回答 / Island also takes `steer`. Sessions of a CLI target without `resume` (see "CLI config") and of `doubao:desktop` return 400 (one-shot Q&A only), and so does one with a plugin that takes a single turn; all others work. An ACP session that has ended is opened again; it is 410 if the agent cannot do that, see "ACP config". An archived ACP, CLI, `grokbot:desktop` or `gemini:web` session is 410, and so is a CLI session after `/open`. For A2A it continues the conversation, or answers the question of the remote agent |
| POST | `/archive` | `sid`；本地会话（ACP / CLI / A2A / `grokbot:desktop` / `gemini:web` / `doubao:desktop`）会像 `/stop` 一样结束任务，再从列表隐藏，日志保留 / local sessions: end the task as `/stop` does, hide the session, keep its log |
| POST | `/open` | `sid`；把一个已做完的 CLI 会话在 agent 的桌面应用里打开，见「在应用里接着说」；其他会话返回 400 / show a finished CLI session in the desktop app of its agent, see "Going on in the app"; any other session is 400 |
| POST | `/stop` | `sid`；ACP / CLI 会结束进程组，`grokbot:desktop` / `gemini:web` / `doubao:desktop` 会请求停止当前轮；A2A 会请对方取消任务，之后不能再 `/send`。ACP、CLI 或插件会话的对话保留时，回答里有 `note`，之后可以接着 `/send`；CLI 命令或 ACP agent 是 paihuo 重启前启动的、停不了时，返回 409。状态记为 `done`，已失败的保持 `failed` / ACP and CLI end the process group; `grokbot:desktop`, `gemini:web` and `doubao:desktop` interrupt the active turn; for A2A, the remote agent is asked to cancel its task, and `/send` no longer works. If the conversation of an ACP, CLI or plugin session stays, the answer has a `note`, and `/send` goes on with it; it is 409 if a CLI command or an ACP agent was started before paihuo restarted and cannot be stopped. The session becomes `done`, a failed one stays `failed` |
| POST | `/resume` `/restart` | `sid`；本地会话（ACP / CLI / A2A / `grokbot:desktop` / `gemini:web` / `doubao:desktop`）返回 400 / local sessions return 400 |
| POST | `/mcp` | 原生 MCP（Streamable HTTP，JSON-RPC 2.0）入口；`GET /mcp` 返回 405（`Allow: POST, DELETE`），`DELETE /mcp` 返回 204 / native MCP Streamable HTTP (JSON-RPC 2.0) endpoint; `GET /mcp` returns 405 (`Allow: POST, DELETE`), `DELETE /mcp` returns 204 |
| — | `sid=<node>/<sid>` | `/wait`、`/show`、`/send`、`/stop`、`/archive`、`/open`、`/resume`、`/restart` 由那台机器回答，见「多台机器」 / `/wait`, `/show`, `/send`, `/stop`, `/archive`, `/open`, `/resume` and `/restart` are answered by that machine, see "Several machines" |
| GET | `/a2a/<target>/.well-known/agent-card.json` | 无鉴权，一个 ACP / CLI 目标的 Agent Card，见「A2A 入口」 / no auth, the Agent Card of one ACP or CLI target, see "A2A server" |
| POST | `/a2a/<target>/` | 发给这个目标的 A2A 请求（JSON-RPC），见「A2A 入口」 / A2A calls to this target (JSON-RPC), see "A2A server" |

`/health` 返回的 JSON：

The JSON that `/health` returns:

```json
{"status": "ok", "version": "0.1.0", "targets": {"island": 3, "acp": 2, "cli": 1, "a2a": 1, "grokbot": 1, "gemini": 1, "doubao": 1, "plugins": 2, "nodes": 1}, "island": "ok"}
```

`targets` 只有数量，名字要带密钥查 `/targets`。`plugins` 是能用的插件一共有多少个目标。`nodes` 是配置里节点的数量，不是目标数。最后的 `island` 是 Island 的状态：`ok`、`missing`（没装）、`not_running`（装了，但 Vibe Island 没有打开）或 `error`（应用开着，或者查不出来，而命令出错或 5 秒内没有回答）；后三种情况下它的目标数是 `null`。`not_running` 不是故障，这时多一个 `hint` 字段，用中英文提示打开 Vibe Island。

`targets` holds only counts; the names are in `/targets`, which needs the key. `plugins` is the number of targets of all plugins that can be used. `nodes` is the number of nodes in the config, not of targets. The last field, `island`, is the state of Island: `ok`, `missing` (not installed), `not_running` (installed, but Vibe Island is not open) or `error` (its command failed or gave no answer within 5 seconds, although the app is open or that cannot be found out). In the last three cases its count is `null`. `not_running` is not a fault; there is then one more field, `hint`, which says in Chinese and English to open Vibe Island.

Island 的结果保留 30 秒，之后的下一次请求会重新查询，一般最多等 5 秒，电脑很忙时可能接近 10 秒；查询期间，其他请求可能拿到最多 1 分钟前的结果。结果是 `not_running` 时，之后的请求还会看应用有没有打开（最多每 2 秒看一次），打开了就马上重新查询；应用刚打开时命令可能还会失败，所以这时的 `error` 只保留 2 秒，这样最多持续 30 秒。ACP、CLI、A2A、插件和节点的数量每次都从配置文件读取，不会启动或联系对方；文件有问题时记为 0。

The answer from Island is kept for 30 seconds. The next request after that asks again and may take up to 5 seconds, or close to 10 on a very busy computer; meanwhile other requests may get an answer up to 1 minute old. After `not_running`, requests also look whether the app has been opened (every 2 seconds at most), and if so, they ask Island again at once. The command may still fail while the app is starting, so an `error` is then kept for 2 seconds only, for up to 30 seconds. The ACP, CLI, A2A, plugin and node counts are read from the config files each time, without starting or asking the other side; a broken file counts as 0.

`report: true` 时会在任务末尾追加：做完最后一行输出 `RESULT: <一句话结论>`，失败输出 `RESULT: FAIL <原因>`。

When `report` is true, the task text gets a suffix asking the agent to end with `RESULT: <one-line conclusion>` or `RESULT: FAIL <reason>`.

ACP 一轮出错，或因拒绝、超出长度提前结束又没有 `RESULT:` 行时，`extract=result` 返回 `FAIL <原因>`。agent 自己返回的错误（例如限流）不会结束会话，可以再 `/send`；但 4 个名额用满时，新任务会先结束一个空闲的会话：先是能重新打开的，它不会丢掉什么；没有时，是失败的，或由 A2A 或批派启动的。几个里面选闲置最久的。

If an ACP turn fails, or ends early without a `RESULT:` line (refusal, length limit), `extract=result` returns `FAIL <reason>`. An error reported by the agent itself, such as a rate limit, does not end the session: `/send` again. When all 4 slots are taken, a new task ends an idle session: first one that can be opened again, because it loses nothing, else a failed one or one started through A2A or in a batch. Of several, it is the one that has been idle for longest.

`/wait` 的响应（用 `run=` 时是其中每一行）和 `/show` 的响应带有两个字段：

The response of `/wait` (with `run=`, every row in it) and of `/show` has two more fields:

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `duration_sec` | 秒数，一位小数。CLI 从启动命令算到命令退出，ACP 和 A2A 是最近一轮的耗时。还在运行时，是到目前为止的时间 / seconds with one decimal. For CLI, from the launch of the command to its exit; for ACP and A2A, the time of the latest turn. While it runs, the time so far |
| `process_exit_code` | 进程的退出码，被信号结束时是负数，例如 `-15`；还在运行时是 `null`。CLI 在超时或 `/stop` 之后也有。ACP 只有 agent 自己退出时才有，由 paihuo 结束的（超时、`/stop`、闲置回收、paihuo 停止）是 `null` / the exit code of the process, negative if a signal ended it, such as `-15`; `null` while it runs. A CLI session also has it after a timeout or `/stop`. An ACP session has it only if the agent exited by itself; if paihuo ended the agent (timeout, `/stop`, idle session, paihuo stopping), it is `null` |

不知道的值是 `null`：Island 会话、A2A 会话的退出码、没能启动的命令、被 paihuo 重启打断的会话、旧版本留下的记录。`exit_code` 是另一回事：它是 paihuo 或 Island 命令本身的状态。

A value that is not known is `null`: Island sessions, the exit code of A2A sessions, commands that could not be started, sessions cut off by a restart of paihuo, and records of an older version. `exit_code` is something else: the status of paihuo or of the Island command.

会话在等你处理时，这两个响应里还有 `attention`，含义见下表；不需要处理时没有这个字段。Island 会话只在 `/wait` 里有。

If the session waits for you, both responses also have `attention`, explained in the next table; otherwise the field is not there. For an Island session, only `/wait` has it.

`/sessions` 和 `/pending` 的每一行，不论来自 Island、ACP、CLI 还是 A2A，字段都相同：

Every row of `/sessions` and `/pending` has the same fields, whether it comes from Island, ACP, CLI or A2A:

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `sid` | 会话编号 / session ID |
| `kind` | `island`、`acp`、`cli`、`a2a`、`grokbot`、`gemini` 或 `doubao`；插件的会话是 `acp` / `island`, `acp`, `cli`, `a2a`, `grokbot`, `gemini`, or `doubao`; `acp` for a session with a plugin |
| `target` | `/start` 用的目标，例如 `cli:codex`；不是由 paihuo 启动的 Island 会话是 `null` / the target given to `/start`, such as `cli:codex`; `null` for an Island session that paihuo did not start |
| `agent` | agent 名称，ACP / CLI / A2A 与 `target` 相同 / name of the agent; for ACP / CLI / A2A the same as `target` |
| `activity` | 状态：`processing`、`waiting_for_input`、`done`、`failed` 等 / the state: `processing`, `waiting_for_input`, `done`, `failed` and so on |
| `attention` | Island 会话在等你处理的事；A2A 会话的对方在等你回答时是 `input-required`，问题在 `/show` 里；其他是空字符串 / what an Island session needs from you; `input-required` if the remote agent of an A2A session waits for your answer (the question is in `/show`); `""` otherwise |
| `result` | 结论行，与结束后 `/show?extract=result` 的结果相同；还在运行或没有结论时是空字符串。Island 会话是 `null`，要用 `/show` 查 / the conclusion line, the same as `/show?extract=result` gives after the end; `""` while it runs or if there is none. `null` for Island sessions: ask `/show` |
| `duration_sec`、`process_exit_code` | 见上表 / see the table above |
| `project` | 项目名。ACP / CLI 是运行目录的最后一级，没有记录目录时是空字符串；A2A 总是空字符串 / name of the project. For ACP / CLI the last part of the folder it runs in, `""` if none was recorded; always `""` for A2A |
| `preview` | `{"user": "..."}`，一小段预览文字，最多 80 字符 / `{"user": "..."}`, a short preview text of at most 80 characters |
| `createdAt` | 开始时间。ACP / CLI / A2A 用 ISO 8601（UTC），Island 的值原样返回 / start time. ISO 8601 in UTC for ACP / CLI / A2A; the value from Island is passed on unchanged |
| `mine` | 是否由 paihuo 启动 / whether paihuo started it |
| `node`、`run` | 只有节点的会话才有，见「多台机器」 / only for sessions of nodes, see "Several machines" |

列表按 `createdAt` 从新到旧排列。读不出时间的行保持原来的顺序，排在最后。

The list is sorted by `createdAt`, newest first. Rows whose time cannot be read keep their order and come last.

ACP / CLI / A2A 会话的结论在这一轮或这个任务结束时定下，之后写进日志的内容不会改变它。

The result of an ACP, CLI or A2A session is settled when its turn or job ends. Text written to the log later does not change it.

`/sessions`、`/pending`、`/targets` 的 `stdout` 不截断。其他响应的 `stdout` 最多 6000 字符。`/show` 超出时先清空 `markdown`（`markdown_truncated`），再丢弃最早的条目（`truncated`），JSON 始终可解析，用 `limit` / `offset` 翻页。其他 Island 输出超出时直接截断，并在响应里带 `"truncated": true`。

The `stdout` of `/sessions`, `/pending` and `/targets` is never cut. Elsewhere it holds at most 6000 characters. `/show` first empties `markdown` (`markdown_truncated`), then drops the oldest items (`truncated`), so the JSON always parses; page with `limit` / `offset`. Other Island output is cut off and the response has `"truncated": true`.

---

## MCP 入口 / MCP endpoint (Streamable HTTP)

**中文。** `paihuo.py` 在 `http://127.0.0.1:8977/mcp`（也接受 `/mcp/`）提供原生 **MCP Streamable HTTP** 入口（JSON-RPC 2.0 over `POST /mcp`；`GET /mcp` 返回 `405`，`DELETE /mcp` 返回 `204`），复用 `api-key.txt` 的 Bearer 鉴权与现有 HTTP 处理逻辑。日常派活只需 4 个核心工具：`targets`、`start`、`wait`、`show`（支持 `limit: 0` 与 `extract: "result"`）。为与 HTTP 路由一一对应，端点同时暴露其余 14 个工具（共 18 个）：`send`、`stop`、`archive`、`open`、`resume`、`restart`、`sessions`、`pending`、`usage`、`earlier`、`find`、`tasks`、`inbox`、`health`。节点的目标和 `sid` 用法相同，`targets`、`sessions`、`pending` 的结果里也有 `nodes`。

**English.** `paihuo.py` serves a native **MCP Streamable HTTP** endpoint at `http://127.0.0.1:8977/mcp` (and `/mcp/`), speaking JSON-RPC 2.0 over `POST /mcp` (`GET /mcp` returns `405`, `DELETE /mcp` returns `204`). It reuses the `api-key.txt` Bearer key and the HTTP route logic. The core dispatch loop uses 4 tools: `targets`, `start`, `wait`, and `show` (including `limit: 0` and `extract: "result"`). For 1:1 parity with HTTP routes, the endpoint also exposes 14 additional tools (18 total): `send`, `stop`, `archive`, `open`, `resume`, `restart`, `sessions`, `pending`, `usage`, `earlier`, `find`, `tasks`, `inbox`, and `health`. Targets and `sid`s of nodes work in the same way, and the results of `targets`, `sessions` and `pending` have `nodes` too.

使用时要知道：

- `wait` 默认等 45 秒（`GET /wait` 仍是 120 秒），因为有些客户端等一次工具调用只等 60 秒。返回 `timed_out: true` 时任务还在做，再调用一次 `wait`。自己写 `timeout` 时，要小于客户端的限制。
- `wait` 或 `show` 的结果里有 `attention: "input-required"` 时，A2A 的 agent 在等你回答：用 `show` 看问题，用 `send` 回答，再 `wait`。`attention` 是其他值（例如 `permission`）时，Island 会话在等用户到 Vibe Island 里处理：要告诉用户，不要只是再 `wait`。`pending` 列出所有这样的会话。
- `usage`、`earlier`、`find`、`tasks`、`inbox` 查的是本机的 Vibe Island，`resume` 和 `restart` 只能用于 Island 会话。没装 Island 时，这 7 个工具返回错误，原因在 `stderr` 里；其他工具不装 Island 也能用。Vibe Island 没有打开时，如果 Island 的命令失败，错误里还有 `"island": "not_running"` 和 `hint`，HTTP 接口也一样，Island 会话的 `start`、`wait`、`show`、`send`、`stop`、`archive` 也一样：请用户打开它再试。`health` 的 `island` 会说明 Island 能不能用。
- `find` 默认最多搜索 30 秒。和 `wait` 一样，自己写 `timeout` 时，要小于客户端的限制。Island 没有回应时，至少要等 60 秒才会返回错误。
- `send` 重新打开已结束的 ACP 会话时，最多要 75 秒。客户端先放弃了，就先用 `wait` 看，不要马上重发：消息可能已经发出。
- 除 `start`、`send`、`stop` 外，工具直接返回内容，不包在 `stdout` 里。`stdout` 里不是完整的 JSON 对象时，返回的和 HTTP 接口一样：例如归档本地会话时它是空的，Island 的输出超过 6000 字符时会被截断，并带 `truncated: true`；`earlier` 和 `inbox` 可以用小一点的 `limit` 再查。`show` 的结果也带 `duration_sec` 和 `process_exit_code`。
- Island 没装、没有打开或出错时，`targets`、`sessions`、`pending` 照样列出其他目标和会话，用 `island`、`hint`（只在没有打开时有）和 `stderr` 说明原因，不算出错；只有 Island 60 秒没有回应、又不是因为没有打开时才算出错，这时什么都不列出。
- 每个工具都标明是否只读（`readOnlyHint`）：对应 GET 接口的只读，对应 POST 接口的不是。有的客户端据此决定要不要先问用户。
- 请求带 `Origin` 头时（网页会带），只接受两种：`localhost`、`127.0.0.1`、`[::1]` 的地址，端口不限；或者 `https://` 加上与 `Host` 头相同的主机和端口。其他一律返回 403。这样可以防 DNS 重绑定：别的网站能让自己的域名指向本机，但在这里通不过 HTTPS。Tailscale Serve 会保留 `Host`，所以它的 HTTPS 地址可以用。不带 `Origin` 的客户端不受影响。
- 支持的协议版本是 `2025-11-25`、`2025-06-18`、`2025-03-26` 和 `2024-11-05`。`MCP-Protocol-Version` 头可以不写；写了别的版本返回 400（`initialize` 除外，它会回答 `2025-11-25`）。
- 请求体最多 1 MB，可以分块发送（`Transfer-Encoding: chunked`）。

What to know when you use it:

- `wait` waits 45 seconds by default (`GET /wait` still 120), because some clients give a tool call only 60. If it returns `timed_out: true`, the task is still running: call `wait` again. If you set `timeout` yourself, keep it below the limit of your client.
- If the result of `wait` or `show` has `attention: "input-required"`, an A2A agent waits for your answer: read the question with `show`, answer with `send`, then `wait` again. Any other `attention`, such as `permission`, means that an Island session waits for the user in Vibe Island: tell the user instead of only calling `wait` again. `pending` lists all such sessions.
- `usage`, `earlier`, `find`, `tasks` and `inbox` ask Vibe Island on this machine, and `resume` and `restart` are for Island sessions only. If Island is not installed, these 7 tools return an error with the reason in `stderr`; all others work without Island. If the Island command fails while Vibe Island is not open, the error also has `"island": "not_running"` and `hint`. The HTTP routes do the same, and so do `start`, `wait`, `show`, `send`, `stop` and `archive` for Island sessions: ask the user to open it, then try again. `island` in the result of `health` says whether Island can be used.
- `find` searches for 30 seconds at most by default. As with `wait`, if you set `timeout` yourself, keep it below the limit of your client. If Island does not answer, the error comes after 60 seconds or more.
- `send` may take 75 seconds when it opens an ended ACP session again. If your client gives up first, look with `wait` before you send again: the message may be on its way.
- Except for `start`, `send` and `stop`, the tools return the content itself, not wrapped in `stdout`. If `stdout` holds no complete JSON object, the result is the same as over HTTP: for example, it is empty after a local session was archived, and Island output of more than 6000 characters is cut off, with `truncated: true`; for `earlier` and `inbox`, ask again with a smaller `limit`. The result of `show` also has `duration_sec` and `process_exit_code`.
- If Island is not installed, not open or fails, `targets`, `sessions` and `pending` still list the other targets and sessions and give the reason in `island`, `hint` (only if it is not open) and `stderr`; that is not an error. Only if Island does not answer within 60 seconds, and not because it is not open, is the call an error, and then nothing is listed.
- Every tool says whether it only reads (`readOnlyHint`): those of GET routes do, those of POST routes do not. Some clients use this to decide whether to ask the user first.
- If a request has an `Origin` header (web pages send one), only two kinds are accepted: an address of `localhost`, `127.0.0.1` or `[::1]` with any port, or `https://` followed by the same host and port as in the `Host` header. Everything else is 403. This stops DNS rebinding: another site can point its own name at this computer, but it cannot get through HTTPS here. Tailscale Serve keeps `Host`, so its HTTPS address works. Clients that send no `Origin` are not affected.
- The supported protocol versions are `2025-11-25`, `2025-06-18`, `2025-03-26` and `2024-11-05`. The `MCP-Protocol-Version` header may be left out; another version in it is 400 (except for `initialize`, which answers `2025-11-25`).
- A request body may have up to 1 MB and may be chunked (`Transfer-Encoding: chunked`).

### 常见调用方配置（优先 MCP，其次 Skill）/ Caller setup (MCP first, Skill fallback)

通用参数 / Common parameters:
- **Transport**: **Streamable HTTP**
- **URL**:
  - 本机调用方（Claude Code、Cursor、Grok CLI 等同机运行）：`http://127.0.0.1:8977/mcp`
  - 云端 / 沙盒 VM 调用方（如 **Muse**、**Grok Bot**）：无法直接访问 `127.0.0.1`。请保持 `paihuo.py` 仅监听 `127.0.0.1:8977`，通过 **Tailscale Serve**（`tailscale serve --bg 8977`，得到 `https://<tailnet-host>/mcp`，需调用方在同一 Tailnet 内）或 **受控 HTTPS 隧道**（如带访问控制的 Cloudflare Tunnel）提供私有 HTTPS 入口；禁止绑定 `0.0.0.0` 或开启无保护的公开 Funnel。
- **Header**: `Authorization: Bearer <api-key.txt 内容>`（勿将密钥放在 URL 查询参数中，也勿直接明文粘贴进聊天记录）

- **Transport**: **Streamable HTTP**
- **URL**:
  - Local callers (Claude Code, Cursor, Grok CLI on the same machine): `http://127.0.0.1:8977/mcp`
  - Cloud / sandboxed VM callers (such as **Muse** or **Grok Bot**): they cannot reach `127.0.0.1` directly. Keep `paihuo.py` bound to `127.0.0.1:8977` and front it with **Tailscale Serve** (`tailscale serve --bg 8977` -> `https://<tailnet-host>/mcp`, if the caller is on the same tailnet) or a **controlled HTTPS tunnel** (such as Cloudflare Tunnel with access control). Never bind `0.0.0.0` or expose an unprotected public Funnel.
- **Header**: `Authorization: Bearer <contents of api-key.txt>` (never put the key in a URL query string or paste it into plain chat)

#### 1. Claude Code / Cursor / 通用本机客户端

运行 `paihuo mcp-config` 可直接生成带配置路径的片段（终端默认带本机密钥，加 `--mask` 脱敏；Agent 自动化加 `--json`）：

Run `paihuo mcp-config` to print ready-to-use snippets with config paths (includes the local key in a terminal unless `--mask` is passed; `--json` uses placeholders by default):

```bash
paihuo mcp-config --client claude-code
paihuo mcp-config --client cursor
paihuo mcp-config --client generic
```

#### 2. Grok Bot / Grok CLI

- **Grok Bot（桌面端 / 云端 Bot）**：在 MCP / Connector 设置中新增 **Streamable HTTP** 类型的 MCP Server，URL 填可达的 `https://<your-host>/mcp`（若支持本机直连则填 `http://127.0.0.1:8977/mcp`），Header 填 `Authorization: Bearer <api-key>`。建议同时将 [`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md) 的内容写入 Bot 的自定义指令，让它默认遵循 `targets -> start(report: true) -> wait -> show(extract: "result")` 流程。
- **Grok CLI（本机）**：可直接用命令行添加，或写入 `~/.grok/config.toml`：

```bash
grok mcp add --transport http paihuo http://127.0.0.1:8977/mcp \
  --header "Authorization: Bearer $(cat ~/.paihuo/api-key.txt)"
```

```toml
# ~/.grok/config.toml
[mcp_servers.paihuo]
url = "http://127.0.0.1:8977/mcp"
headers = { "Authorization" = "Bearer <PAIHUO_API_KEY>" }
```

可选把 `skills/paihuo` 复制到 `~/.grok/skills/`，约束其只取 `RESULT:` 结论行。

- **Grok Bot (desktop / cloud bot)**: Add a **Streamable HTTP** MCP server in its MCP / Connector settings with your reachable `https://<your-host>/mcp` URL (or `http://127.0.0.1:8977/mcp` if it runs locally) and header `Authorization: Bearer <api-key>`. Optionally add [`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md) to the bot's custom instructions so it follows the conclusion-only `targets -> start(report: true) -> wait -> show(extract: "result")` workflow.
- **Grok CLI (local)**: Run the `grok mcp add` command above or add `[mcp_servers.paihuo]` to `~/.grok/config.toml`, and optionally copy `skills/paihuo` to `~/.grok/skills/`.

#### 3. Muse

Muse 运行在独立云端 VM 中，无法直接访问本机 `127.0.0.1`，需先通过 Tailscale Serve 或受控 HTTPS 隧道准备私有 HTTPS 入口（`https://<your-host>/mcp`）：

- **方式一（优先：MCP Streamable HTTP）**：在 Muse 的外部 MCP / 连接器设置中添加 Streamable HTTP 服务，URL 填 `https://<your-host>/mcp`，Header 填 `Authorization: Bearer <api-key>`（将密钥保存在 Muse 的密钥/环境变量设置中，勿发在普通对话里）。
- **方式二（其次：Skill / HTTP 回退）**：如果当前环境不便直配 Streamable HTTP MCP，可将 [`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md) 作为 Skill 或指令交给 Muse，将最后一节里的地址改为 `https://<your-host>`，并把密钥配置到 Muse 的密钥/环境变量中，按 HTTP 接口调用 `/targets`、`/start`、`/wait`、`/show?extract=result`。

Muse runs inside its own cloud VM and cannot reach `127.0.0.1` directly. Set up a private HTTPS endpoint first via Tailscale Serve or a controlled HTTPS tunnel (`https://<your-host>/mcp`):

- **Option 1 (Preferred: MCP Streamable HTTP)**: Add a Streamable HTTP MCP server in Muse's connector / tool settings with URL `https://<your-host>/mcp` and header `Authorization: Bearer <api-key>` (store the key in Muse's secrets/env settings rather than plain chat).
- **Option 2 (Fallback: Skill / HTTP)**: If Streamable HTTP MCP is not available in your Muse environment, give Muse [`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md) as a skill or custom instruction, put `https://<your-host>` in place of the address in its last section, and store the Bearer key in Muse's secret/env settings to call `/targets`, `/start`, `/wait`, and `/show?extract=result` over HTTP.

#### 快速连通性检查 / Quick connectivity check

```bash
KEY=$(cat ~/.paihuo/api-key.txt)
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

三个桥接模块都是可选的纯标准库文件（`grokbot_desktop.py`、`gemini_web.py`、`doubao_desktop.py`），仅通过本机回环 CDP 通信，不读取浏览器或应用的登录凭据文件；缺失对应文件，或本机没有对应的程序时，对应目标不会出现在 `/targets` 中，`/health` 中计数为 `0`，`/start` 返回 400。文件加载失败（例如端口变量不是 1 到 65535 的数字）时也一样，paihuo 会在 stderr 写一行原因，其他目标照常使用。

All three bridges are optional stdlib-only modules (`grokbot_desktop.py`, `gemini_web.py`, `doubao_desktop.py`) that speak only to local loopback CDP ports without reading login-state files. If a module file or its program is absent, the target is omitted from `/targets` and counted as `0` in `/health`, and `/start` returns 400. The same happens if the file does not load, for example because a port variable is not a number from 1 to 65535: paihuo writes one line with the reason to stderr, and all other targets keep working.

**调试端口开着时，本机上的任何程序都能以已登录的账号操作。** 请用单独的账号；用完后关掉那个 Chrome，或退出 Grok Bot / 豆包工作。

**While a debug port is open, any program on this computer can act as the signed-in account.** Use a separate account, and close that Chrome, or quit Grok Bot / Doubao Work, when you are done.

这些目标都一样：到了时间上限，或发出任务后出错，paihuo 会请对方停下。页面短暂断开时会重新连接。没能发出去的任务很快就会失败，并说明原因。

For all of these targets: at the time limit, or after an error once the task was sent, paihuo asks the other side to stop. If the page is gone for a moment, paihuo connects again. A task that could not be sent fails soon, with the reason.

### `grokbot:desktop`（实验性 / Experimental）

- 通过本机 CDP 连接 Grok Bot 桌面端（默认端口 `9333`，环境变量 `GROKBOT_CDP_PORT`、`GROKBOT_APP`），应用存在时才会列出；最多同时 1 路，单轮默认上限 600 秒。
- `/start` 中可用 `model` 指定 bot 名称或 ID；`folder` 与 `effort` 会列入 `ignored`。支持 `/send` 复用同一 bot 继续对话、`/stop` 中断当前轮、`/archive` 归档。
- Grok Bot 没开时，paihuo 会带调试端口启动它。已经开着但没有调试端口时，这一轮会失败并说明原因；paihuo 不会关掉它，请先自己退出再派活。
- Connects to the Grok Bot desktop app over local CDP (`GROKBOT_CDP_PORT` default `9333`, `GROKBOT_APP` default `/Applications/Grok Bot.app`). It is listed only if the app exists. Concurrency is limited to 1; default turn timeout is 600 seconds. Use `model` on `/start` to select a bot by name or id (`folder` and `effort` are listed in `ignored`). Supports multi-turn `/send`, `/stop`, and `/archive`. If Grok Bot is not running, paihuo starts it with the debug port. If it is open without that port, the turn fails and says so; paihuo never quits it, so quit it yourself before you dispatch.

### `gemini:web`（实验性 / Experimental）

- 通过本机 Chrome CDP 操作 `gemini.google.com`（默认端口 `9222`，环境变量 `GEMINI_CDP_PORT`、`GEMINI_CDP_WS_URL`、`GEMINI_CHROME_BIN`、`GEMINI_CHROME_PROFILE`、`GEMINI_WEB_URL`），最多同时 1 路，单轮默认上限 600 秒。有 Chrome，或设置了 `GEMINI_CDP_PORT` 或 `GEMINI_CDP_WS_URL` 时才会列出。
- 可用 `python3 gemini_web.py check` 检查 CDP 状态，或用 `python3 gemini_web.py launch` 启动专用 Chrome profile（默认存放在仓库目录下的 `chrome-profile/`，权限 `0700`，已加入 `.gitignore`，不触碰系统默认 Chrome profile），手动登录一次后即可使用。以后没有可用的 Chrome 开着时，paihuo 派活时会自己打开这个专用 Chrome。从没用过 `launch`（还没有这个 profile）时不会打开，这一轮会失败并说明怎么做。
- `/start` 忽略 `folder`、`model`、`effort`（列入 `ignored`）。支持 `/send` 在原标签页继续对话（标签页已关，或已转到别的网页或对话时，在新标签页重新打开原对话，不会用别的 Gemini 标签页）、`/stop` 点击停止按钮、`/archive` 归档。一轮进行中，如果你在它的标签页里打开别的网页或对话，这一轮会失败；那里的内容不会当作结果，paihuo 也不会在那里点停止。归档后 Gemini 标签页仍开着，请自己关。
- 配置的端口没有回应时，如果你日常用的 Chrome 开着远程调试（它的 `DevToolsActivePort` 文件里的端口有回应），paihuo 会用日常的 Chrome 和其中登录的账号。`launch` 只看配置的端口；端口已被别的程序（例如日常的 Chrome）占用时，它会报错，请把 `GEMINI_CDP_PORT` 设成别的端口，paihuo 也要用同一个值。
- 配套的 `gemini_web_images.py` 复用 `gemini_web.py`，通过回环 CDP（页面资源缓存、`Network.loadNetworkResource` + `IO.read` 或页内 `fetch`/canvas，不读登录态文件、不导 Cookie）将 Gemini 生成的图片下载到本地，并按文件头校验图片格式。`gemini:web` 默认保存到 `logs/images/<sid>/`（可用 `GEMINI_IMAGES_DIR` 覆盖），下载后的本地路径会写入回复正文、`result` 以及 `/show`（含 `extract=result` 和 MCP `show`）的 `files` 字段（仅本轮有文件时出现）。也可以单独运行：`python3 gemini_web_images.py tabs`、`fetch [--target-id ID|--tab-url URL] [--out-dir DIR] [--all] [--full-size]`、`run [--out-dir DIR] <prompt>`。
- Drives `gemini.google.com` over local Chrome CDP (`GEMINI_CDP_PORT` default `9222`, optional `GEMINI_CDP_WS_URL`, `GEMINI_CHROME_BIN`, `GEMINI_CHROME_PROFILE`, `GEMINI_WEB_URL`). It is listed only if Chrome exists or `GEMINI_CDP_PORT` or `GEMINI_CDP_WS_URL` is set. Concurrency is limited to 1; default turn timeout is 600 seconds. Run `python3 gemini_web.py check` to inspect CDP status or `python3 gemini_web.py launch` to open a dedicated Chrome profile (default `./chrome-profile/`, mode `0700`, gitignored; never touches the default browser profile), and sign in there once. From then on, if no Chrome that paihuo can use is open, paihuo opens this one itself for a task. If `launch` was never used, so that there is no such profile, it does not: the turn fails and says what to do. `/start` ignores `folder`, `model`, and `effort`. `/send` goes on in the original tab; if that is closed, or shows another site or conversation by now, it opens the conversation again in a new tab and never uses another Gemini tab. If you open another site or conversation in that tab during a turn, the turn fails; what is there is not taken as the result, and paihuo does not press stop there. Also supports `/stop` and `/archive`; after `/archive` the Gemini tab stays open, so close it yourself. If nothing answers on the configured port and your everyday Chrome has remote debugging on (the port in its `DevToolsActivePort` file answers), paihuo uses that Chrome and the account signed in there. `launch` looks only at the configured port. If another program already uses it, for example your everyday Chrome, `launch` fails and says so: set `GEMINI_CDP_PORT` to another port, for paihuo too.
- The companion script `gemini_web_images.py` reuses `gemini_web.py` to download generated images over loopback CDP (`Page.getResourceContent`, `Network.loadNetworkResource` + `IO.read`, or in-page `fetch`/canvas; no login-state file reads and no cookie export) with magic-byte validation. For `gemini:web`, images are saved to `logs/images/<sid>/` by default (override with `GEMINI_IMAGES_DIR`), and local paths appear in the reply markdown, `result`, and the `files` field of `/show` (including `extract=result` and MCP `show`) whenever the turn downloaded files. It can also be run standalone: `python3 gemini_web_images.py tabs`, `fetch [--target-id ID|--tab-url URL] [--out-dir DIR] [--all] [--full-size]`, and `run [--out-dir DIR] <prompt>`.

### `doubao:desktop`（实验性，不保证维护 / Experimental, unmaintained）

- **实验性、不保证长期维护**：依赖本机豆包工作（`DoubaoWork.app`）或豆包桌面端（`Doubao.app`），非官方本地 API；客户端界面改版可能随时导致失效，失效后可直接删除或停用 `doubao_desktop.py`。
- 通过本机回环 CDP（默认端口 `9334`，环境变量 `DOUBAO_CDP_PORT`、`DOUBAO_APP`、`DOUBAO_PROFILE`）以独立 profile（默认 `./doubao-profile/`，权限 `0700`，已加入 `.gitignore`）启动并操作 DOM。不读取 vault 或任何登录态文件、不解密、不使用 GUI 坐标点击。
- 可用 `python3 doubao_desktop.py check` 查看状态、`python3 doubao_desktop.py launch` 拉起并首次手动登录一次、`python3 doubao_desktop.py close` 关闭调试实例。如果已有未开调试端口的豆包工作窗口在运行，paihuo 不会替你退出它，会报错并请你先手动退出再派活。
- **单轮新任务一问一答**：每次 `/start` 新建工作任务并切换至云端运行/云电脑；切换失败会中止而不发送。回复期间若出现动手执行动作块或切回本地电脑（`runtime_type == 2`），paihuo 会立即请求停止并判定失败，不采用该回复。完整回复写入 `logs/<sid>.md`，`registry.json` 只存 `RESULT:` 结论行。
- `/start` 忽略 `folder`、`model`、`effort`（列入 `ignored`）。不支持续发：`/send` 返回 400，`/resume` 与 `/restart` 返回 400。最多同时 1 路，单轮默认上限 600 秒。支持 `/stop` 与 `/archive`。
- **安全提示**：调试端口开着时，本机其他程序都能操作当前已登录账号；请使用单独账号，用完后运行 `python3 doubao_desktop.py close` 或退出豆包工作。
- **Experimental, unmaintained**: depends on the local `DoubaoWork.app` (or `Doubao.app`) client rather than an official local API. Client UI updates may break it at any time, and long-term maintenance is not guaranteed (remove or disable `doubao_desktop.py` if it breaks). Connects only over loopback CDP (`DOUBAO_CDP_PORT` default `9334`, `DOUBAO_APP`, `DOUBAO_PROFILE` default `./doubao-profile/`, mode `0700`, gitignored) with DOM-only operations: no login-state/vault reading, no decryption, and no GUI coordinate clicks. Run `python3 doubao_desktop.py check` to inspect status, `python3 doubao_desktop.py launch` to open and sign in once, or `python3 doubao_desktop.py close` to stop the debug instance. Never quits an existing user window. One-shot Q&A per `/start`: creates a new work task and switches to Cloud Computer mode (aborts before sending if switching fails); stops and fails the turn immediately without adopting the reply if action blocks appear or runtime switches to local PC (`runtime_type == 2`). Full text goes to `logs/<sid>.md` and `registry.json` stores only the `RESULT:` conclusion line. Ignores `folder`, `model`, and `effort`; `/send`, `/resume`, and `/restart` return 400. Concurrency is 1; default timeout is 600 seconds. Supports `/stop` and `/archive`. While the debug port is open, any local process can drive the signed-in account: use a separate account and close/quit Doubao Work afterwards.

---

## 让别的 agent 来派活（Skill / HTTP 回退）/ Let another agent dispatch (Skill / HTTP fallback)

**优先通过上一节的 MCP（Streamable HTTP）接入**；如果调用方不支持 MCP，或希望用统一指令约束已接入 MCP 的调用方（如 Claude Code、Grok Bot、Muse）默认只取 `RESULT:` 结论行，可使用 [`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md)。它说明了怎么派活、等结果、查状态，出错怎么办，以及哪些事不能做。能跑命令或能发 HTTP 的 Personal Agent 都可以用。接入分三步：

**Prefer the MCP (Streamable HTTP) setup above first.** If a caller does not support MCP, or you also want to guide an MCP caller (such as Claude Code, Grok Bot, or Muse) to stick to the conclusion-only `RESULT:` workflow, use [`skills/paihuo/SKILL.md`](skills/paihuo/SKILL.md). It explains how to dispatch, wait, inspect status, handle errors, and respect guardrails. Any personal agent that can run commands or send HTTP requests can use it. Three steps:

1. 把 `skills/paihuo` 文件夹复制到 agent 放 Skill 的地方，例如 Claude Code 是 `~/.claude/skills/`、Grok CLI 是 `~/.grok/skills/`。没有 Skill 目录功能的 agent（如 Grok Bot / Muse 对话指令），把 `SKILL.md` 的内容贴进它的自定义指令 / Copy the folder `skills/paihuo` to where the agent keeps its skills, for example `~/.claude/skills/` for Claude Code or `~/.grok/skills/` for Grok CLI. If the agent has no skills directory (such as Grok Bot or Muse custom instructions), paste the content of `SKILL.md` into its custom instructions
2. 本机的 agent 能跑 `paihuo` 命令就不用再配置，它自己会找到服务和密钥；云端 / VM 上的 agent 只能发 HTTP，把 `SKILL.md` 最后一节里的地址换成你的 Tailscale Serve 或受控 HTTPS 隧道地址 / An agent on this computer that can run the `paihuo` command needs no settings: the command finds the service and the key. One in the cloud or on a VM can only send HTTP: in the last section of `SKILL.md`, put your Tailscale Serve or controlled HTTPS tunnel URL in place of the address
3. 只能发 HTTP 的 agent，把 `api-key.txt` 里的密钥填进它的密钥设置，不要发在聊天里 / For an agent that can only send HTTP, enter the key from `api-key.txt` in its settings for secrets, not in the chat

默认 `127.0.0.1` 仅限本机运行的 agent 直连；运行在云端或独立 VM 的 agent（如 Muse、Grok Bot）需先通过 Tailscale Serve 或受控 HTTPS 隧道转发，绝不要把 `paihuo` 绑定到 `0.0.0.0`。能读 `api-key.txt` 或持有 Bearer 密钥的 agent 可以使用 paihuo 的全部功能，只给信任的 agent 接入。

By default `127.0.0.1` is reachable only from agents running on this machine; cloud or VM-hosted agents (such as Muse or Grok Bot) require Tailscale Serve or a controlled HTTPS tunnel—never bind `paihuo` to `0.0.0.0`. Any agent with `api-key.txt` or the Bearer key can use everything paihuo offers, so connect only agents you trust.

---

## A2A 入口 / A2A server

支持 [A2A 协议](https://a2a-protocol.org)的 agent 可以直接给 paihuo 派活，不用写适配。每个 ACP / CLI 目标有自己的地址，以 `/` 结尾：

Agents that speak the [A2A protocol](https://a2a-protocol.org) can send tasks to paihuo directly, without an adapter. Every ACP and CLI target has its own address, which ends in `/`:

```
http://127.0.0.1:8977/a2a/acp:mock/
http://127.0.0.1:8977/a2a/cli:codex/
```

调用方要配置两样：这个地址，和作为 Bearer token 的密钥（`api-key.txt` 的内容）。目标的介绍（Agent Card）在这个地址后面的 `.well-known/agent-card.json`，不用密钥。`http://127.0.0.1:8977/` 本身没有 Agent Card，Island 目标、`a2a:` 目标和节点的目标也没有。

A caller needs two settings: this address, and the key (the content of `api-key.txt`) as its Bearer token. The description of the target, its Agent Card, is at `.well-known/agent-card.json` below the address and needs no key. `http://127.0.0.1:8977/` itself has no Agent Card, and neither have Island targets, `a2a:` targets and the targets of nodes.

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

- ACP agent 记得前面的内容。会话已经结束时（闲置 15 分钟、超时、被取消、让出名额、agent 进程已退出，或 paihuo 重启过），paihuo 会重新打开它，见「ACP 配置」；打开失败时返回错误 `-32603` 和原因，可以再发一次；一直失败时，可能是 agent 已经没有这段对话了，只是没有说清楚：换一个 `contextId`，或用 `/archive` 归档原来的会话。agent 不支持，或回答说没有这段对话时，paihuo 会另开一个，并在 `metadata.paihuo.note` 里说明它不记得之前的任务。
- An ACP agent remembers what came before. If its session is over (idle for 15 minutes, timed out, canceled, its slot given up, the agent process gone, or paihuo restarted), paihuo opens it again, see "ACP config". If that fails, the answer is error `-32603` with the reason, and you can send the message again. If it keeps failing, the agent may no longer have the conversation without saying so clearly: use another `contextId`, or `/archive` the old session. If the agent cannot do it, or says that it does not have the conversation, paihuo starts a new one and says in `metadata.paihuo.note` that it does not remember the earlier tasks.
- 写了 `resume` 的 CLI 目标也记得，闲置、被取消或 paihuo 重启之后都能接着说；不能接着说时（例如已归档，或已在应用里打开），同样另开一个并加上说明。任务失败、原因是 `No conversation found` 之类的话时，是 agent 自己没有这段对话了，换一个 `contextId`。没有写的每次都重新开始，不记得前面的内容。
- A CLI target with `resume` remembers too, also after a long pause, a canceled task or a restart of paihuo. If it cannot go on (the session is archived or was opened in the app, for example), paihuo starts a new one with the same note. If a task fails with words like `No conversation found`, the agent itself no longer has the conversation: use another `contextId`. A CLI target without `resume` starts afresh each time and remembers nothing.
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
- 4 个 ACP 名额都在忙，或被 `/start` 单独派的、不能重新打开的会话占着时，新任务返回错误 `-32603`，内容是 `acp concurrency limit`；CLI 任务同样最多 4 个。
- If all 4 ACP slots are busy, or held by sessions that `/start` has started one by one and that cannot be opened again, a new task gets error `-32603` with `acp concurrency limit`. CLI tasks have a limit of 4 as well.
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

### 会话结束之后 / After the end of a session

ACP 会话在这些时候结束：空闲 15 分钟、给新任务让出名额、`/stop`、超时、agent 崩溃，或 paihuo 停止。之后能不能接着说，看 agent 自己在 ACP 里报了什么：报了 `sessionCapabilities.resume` 或 `loadSession` 的就能。你照常 `/send`，paihuo 重新启动 agent，让它从自己的存档里打开原来的对话，再开始这一轮；`sid` 不变。

An ACP session ends after 15 idle minutes, when new work takes its slot, with `/stop`, after a timeout, when the agent crashes, and when paihuo stops. Whether it can go on depends on what the agent itself says in ACP: it can with `sessionCapabilities.resume` or `loadSession`. Just use `/send`: paihuo starts the agent again, lets it open the conversation from its own store, and begins the turn. The `sid` stays the same.

- 两样都没报的 agent，以及这个版本之前开始的会话，和以前一样返回 410 `acp session expired`。
- With an agent that says neither, and for sessions from before this version, the answer is 410 `acp session expired`, as before.
- `/stop` 的回答里有 `"note": "the conversation stays: send continues it"` 时，对话还在。要彻底结束，用 `/archive`，之后 `/send` 返回 410。
- If the answer of `/stop` has `"note": "the conversation stays: send continues it"`, the conversation is still there. To end it for good, use `/archive`; `/send` is 410 after that.
- 启动 agent 和打开对话一共最多 75 秒，`/send` 等它打开才返回。这时再发一条返回 409。`/stop` 会中断它：那条 `/send` 返回 409 `acp session was stopped`，消息没有发出。
- Starting the agent and opening the conversation may take 75 seconds together, and `/send` answers after that. Another message in the meantime is 409. `/stop` breaks it off: that `/send` is 409 `acp session was stopped`, and its message was not sent.
- 4 个名额都在忙时，`/send` 返回 429。对话还在，等一个做完再发。
- While all 4 slots are at work, `/send` is 429. The conversation stays: send again when one is done.
- 没打开时，上一轮的结论还在。agent 回答说没有这段对话，返回 410；其他原因返回 502 `acp reopen failed`，详情在 `stderr`，可以再试。有些 agent（例如 OpenCode 1.19.6）没有这段对话时也只报一般的错误，同样是 502：再试还是这样，就重新 `/start`。
- If it does not open, the result of the last turn is still there. The answer is 410 if the agent says that it does not have the conversation, else 502 `acp reopen failed` with the reason in `stderr`, and you can try again. Some agents, such as OpenCode 1.19.6, report only a general error when the conversation is gone, so that is 502 too: if it keeps failing, use `/start` again.
- 重新打开时，按那时的 `acp-targets.json` 运行：`permission` 改了就用新的，目标删掉了返回 410 `acp target is gone`。目录也重新检查：不在了返回 400，不再允许返回 403。没有结束的会话还是原来的权限；要马上换，先 `/stop`。
- It is opened with `acp-targets.json` as it is then: a changed `permission` counts, and a target that was deleted is 410 `acp target is gone`. The folder is checked again too: 400 if it is gone, 403 if it is no longer allowed. A session that has not ended keeps the permission it has; to change that at once, use `/stop` first.
- paihuo 崩溃时，agent 的输入会关闭，它应该自己退出，但可能先把手上那一轮做完；它留在后台的程序（例如开发服务器）也算还没退出。`/send` 最多等它 10 秒，还没退出就返回 409；`/stop` 停不了它，也一样；`/archive` 只把会话隐藏起来，并在 `note` 里说明。要等它做完，或自己结束那个进程。
- If paihuo crashes, the input of the agent closes, and it should exit by itself, but it may finish its turn first. A program that it left running, such as a dev server, counts as well. `/send` waits up to 10 seconds for it, then the answer is 409. `/stop` cannot end it and does the same; `/archive` only hides the session and says so in `note`. Wait for the agent, or end the process yourself.
- 用 OpenCode 1.19.6 试过（`"cmd": "opencode", "args": ["acp"]`）：paihuo 重启之后，和一轮中途 `/stop` 之后，它都记得前面的话。其他 agent 还没有试过。
- Tried with OpenCode 1.19.6 (`"cmd": "opencode", "args": ["acp"]`): it remembered what came before, both after a restart of paihuo and after a `/stop` in the middle of a turn. Other agents have not been tried.

`examples/mock_acp.py` 是无第三方依赖的 ACP v1 假 agent，用来自测权限往返和 `RESULT:` 行。

`examples/mock_acp.py` is a stdlib ACP v1 stub for permission round-trips and the `RESULT:` line.

---

## CLI 配置 / CLI config

复制示例后按本机改：

Copy the example and edit it for this machine:

```bash
cp cli-targets.example.json cli-targets.json
```

每项字段：`name`、`cmd`、`args`（字符串数组，用 `{prompt}` 占位）、`extract`（`last-line`，或 `json-field:<path>`：取最后一个带这个字段的 JSON 行，有 `RESULT:` 行就只取这一行，没有就取整段文字），以及可选的 `timeout`（一轮的秒数上限，取值规则同 ACP）。`new`、`resume`、`session_id`、`error` 让目标能接着说，`open` 让你在应用里接着说，见下文。`/start` 的 `target` 写成 `cli:claude`、`cli:codex`、`cli:codebuddy`、`cli:dsh`、`cli:grok`、`cli:opencode`。进程以 argv 启动，不经过 shell；超过 `timeout`（默认 600 秒）后对进程组 SIGTERM/SIGKILL。stdout 直接写入 `logs/<sid>.md`，stderr 写入 `logs/<sid>.stderr.log`，registry 只存提取出的结论。

Each entry has `name`, `cmd`, `args` (string array with a `{prompt}` placeholder), `extract` (`last-line`, or `json-field:<path>` for the last JSON line that has this field: its `RESULT:` line if there is one, else the whole text), and an optional `timeout` (the limit for one turn, with the same values as for ACP). `new`, `resume`, `session_id` and `error` let a target go on with a conversation, and `open` lets you go on in the app, see below. Start with `target` set to `cli:claude`, `cli:codex`, `cli:codebuddy`, `cli:dsh`, `cli:grok`, or `cli:opencode`. The process is spawned with argv and no shell; after `timeout` seconds (600 by default) the process group is killed. stdout goes straight to `logs/<sid>.md`, stderr to `logs/<sid>.stderr.log`, and the registry stores only the extracted conclusion.

`cmd` 和 `args` 里的路径，规则同 ACP：带 `/`、以 `.` 或 `~` 开头、或以 `.py` `.sh` 等结尾的值，相对于 `paihuo.py` 所在目录解析。带 `{prompt}` 的，和 `Bash(./test.sh)`、`Edit(src/**)` 这样的权限规则除外，它们原样传给命令。

Paths in `cmd` and `args` follow the rule of ACP: a value that contains `/`, starts with `.` or `~`, or ends in `.py`, `.sh` and so on resolves against the directory that contains `paihuo.py`. A value with `{prompt}`, and a permission rule such as `Bash(./test.sh)` or `Edit(src/**)`, is passed on unchanged.

运行中就能用 `/show` 查看已写出的输出，超时或 `/stop` 之后也会保留。命令自己缓冲输出或只在最后打印时，中途看不到内容；不带 `--json` 的 `codex exec` 就是这样，它的进度写在 `logs/<sid>.stderr.log`。日志文件打不开时，命令不会启动，会话记为 `failed`。

`/show` returns what has been written so far while the command runs, and the output is kept after a timeout or `/stop`. A command that buffers its output, or prints only at the end, shows nothing until then. `codex exec` without `--json` is one of these; its progress is in `logs/<sid>.stderr.log`. If a log file cannot be opened, the command is not started and the session becomes `failed`.

命令退出后，paihuo 最多再等 1 秒，让它的子进程写完最后几行，然后结束会话。留在后台的子进程不会被结束，之后的输出仍可能写进日志，但不会改变结论。

When the command exits, paihuo waits up to 1 second for its child processes to write their last lines, then ends the session. Child processes left in the background are not ended; they may still write to the log, but that does not change the result.

prompt 以 `-` 开头、又放在参数最前面时，paihuo 会在前面补一个空格，免得 CLI 把它当成选项。`--prompt={prompt}` 这类参数不变。

If a prompt begins with `-` and comes first in its argument, paihuo puts a space in front so the CLI does not read it as an option. Arguments such as `--prompt={prompt}` stay as they are.

退出码不为 0 时，结果一定以 `FAIL` 开头。结论本身以 `FAIL` 开头就保留，否则记为 `FAIL exit <退出码>: <原因>`：原因先取 `error` 指定的字段（没有写 `error` 就跳过），再取提取出的结论，没有结论就取 stderr 最后一个非空行，都没有就只写退出码。结果是一行，最多 300 字符。命令无法启动时记为 `FAIL cannot start: <系统错误>`。

If the exit code is not 0, the result always begins with `FAIL`. A conclusion that already begins with `FAIL` is kept. Otherwise the result is `FAIL exit <code>: <reason>`, where the reason is the field named by `error` if the entry has it, else the extracted conclusion, else the last non-empty stderr line; with none of these, only the code is given. It is one line of at most 300 characters. A command that cannot be started gives `FAIL cannot start: <system error>`.

### 支持的 CLI / Supported CLIs

示例配置里有下面几个。命令取自各自的 `--help`，`codebuddy` 已在 2.191.3 实测。都要先装好；除 OpenCode 外都要先登录，`dsh` 用的是 API key。

These are in the example config. The commands come from each tool's `--help`; that of `codebuddy` was tried with 2.191.3. Install the tool first, and log in to it, except for OpenCode; `dsh` takes an API key.

| `target` | 命令 / Command | 说明 / Notes |
| --- | --- | --- |
| `cli:claude` | `claude -p` | 能接着说，只读，见下文「能做什么，怎么放开」；`-p` 等同 `--print` / can go on, only reads, see "What it may do" below; `-p` is the same as `--print` |
| `cli:codex` | `codex exec --json` | 能接着说，只读。`folder` 不在 Git 仓库里时它拒绝运行，在 `exec` 后面加 `--skip-git-repo-check` 才放行。不写 `folder` 也会这样：快速安装的 `workspace/` 不在仓库里 / can go on, only reads. It refuses to run if `folder` is not in a Git repository; `--skip-git-repo-check` after `exec` allows it. The same happens without `folder`: the `workspace/` of the quick install is not in a repository |
| `cli:codebuddy` | `codebuddy -p` | CodeBuddy Code。能接着说，只读，已在 2.191.3 实测，见下文「CodeBuddy Code」 / CodeBuddy Code. Can go on, only reads, tried with 2.191.3, see "CodeBuddy Code" below |
| `cli:dsh` | `dsh headless --json` | DeepSeek Harness。能接着说，只读，见下文「DeepSeek Harness」 / DeepSeek Harness. Can go on, only reads, see "DeepSeek Harness" below |
| `cli:grok` | `grok -p` | 等同 `--single` / same as `--single` |
| `cli:opencode` | `opencode run` | 不登录时用它自带的免费模型。默认不询问就改文件、跑命令 / uses its own free model without a login. By default it edits files and runs commands without asking |

其他 CLI 只要能单次运行、把结果打印到 stdout，就可以照样加进 `cli-targets.json`。

Any other CLI that can run once and print its answer to stdout can be added to `cli-targets.json` in the same way.

### 接着说 / Going on with a conversation

写了 `resume` 的目标记得前面的对话。每次 `/send`，paihuo 都用 agent 自己给这段对话的编号再启动一次命令，由 agent 从自己的存档里读回前面的内容；`sid` 不变。示例里的 `claude` 和 `codex` 就是这样：

A target with `resume` remembers the conversation. For every `/send`, paihuo starts the command again with the id that the agent itself has for this conversation, and the agent reads what came before from its own store. The `sid` stays the same. `claude` and `codex` in the example work like this:

```json
[
  {"name": "claude", "cmd": "claude",
   "args": ["-p", "--permission-mode", "default",
            "--disallowedTools", "Edit,Write,NotebookEdit,Bash,mcp__*",
            "{session}", "{prompt}"],
   "new": ["--session-id", "{id}"], "resume": ["--resume", "{id}"],
   "open": ["claude", "--desktop", "--resume", "{id}"],
   "extract": "last-line"},
  {"name": "codex", "cmd": "codex",
   "args": ["exec", "--json", "--sandbox", "read-only", "{session}", "{prompt}"],
   "resume": ["resume", "{id}"], "session_id": "json-field:thread_id",
   "open": ["open", "-b", "com.openai.codex", "codex://threads/{id}"],
   "extract": "json-field:item.text", "error": "json-field:error.message"}
]
```

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `{session}` | `args` 里单独的一项，正好出现一次。第一轮换成 `new`，以后每一轮换成 `resume` / one whole item of `args`, exactly once. `new` takes its place in the first turn, `resume` in every later one |
| `resume` | 以后各轮的参数，其中要有 `{id}` / the arguments for every later turn, with `{id}` in them |
| `new` | 第一轮的参数，可以不写 / the arguments for the first turn; may be left out |
| `session_id` | `json-field:<path>`：输出里的哪个字段是编号。`new` 里有 `{id}` 时编号由 paihuo 生成，就不写它；没有时必须写 / `json-field:<path>`: the field of the output that has the id. If `new` has `{id}`, paihuo makes the id: then leave this out. Otherwise it is needed |
| `error` | 可选，`json-field:<path>`：退出码不为 0 时，哪个字段是原因 / optional, `json-field:<path>`: the field that has the reason when the exit code is not 0 |
| `open` | 可选，一条完整的命令，在应用里打开这段对话；`{id}` 要在第一项之后。只有第一项按 `cmd` 的规则解析路径，见下一节 / optional, a whole command that shows the conversation in the app, with `{id}` after the first item. Only the first item follows the rule for paths in `cmd`; see the next section |

写得不对的一项会被跳过，不出现在 `/targets` 里。没有 `resume` 时，另外五个不起作用，会话不能 `/send`。

An entry that breaks these rules is skipped and does not appear in `/targets`. Without `resume` the other five mean nothing, and its sessions cannot `/send`.

- 停止、超时、失败，或 paihuo 重启之后，都可以接着 `/send`。归档或用 `/open` 打开之后不行，第一轮的命令没能启动、或还没报出编号就结束的也不行，返回 410。
- `/send` works after a stop, a timeout, a failure or a restart of paihuo. It is 410 after `/archive` or `/open`, or if the command of the first turn could not start or ended before it said its id.
- 编号由 paihuo 生成时（`claude`），paihuo 不知道 agent 有没有存下对话。第一轮很早就结束了（例如参数写错，或马上被停止），或者对话已经被 agent 删掉时，`/send` 照样返回 200，但这一轮会失败，原因是 agent 自己的话，例如 `No conversation found`。这时要重新 `/start`。Claude Code 默认在 30 天后删除对话，由它设置里的 `cleanupPeriodDays` 决定。
- If paihuo makes the id (`claude`), it does not know whether the agent has stored the conversation. If the first turn ended very early (a wrong argument, or stopped at once), or the agent has deleted the conversation since, `/send` is still 200, but the turn fails with the agent's own words, such as `No conversation found`. Then use `/start` again. Claude Code deletes conversations after 30 days, unless `cleanupPeriodDays` in its settings says otherwise.
- 每一轮都按现在的 `cli-targets.json` 运行，其余参数和第一轮相同。改了参数，下一轮就生效；目标删掉了或没有 `resume` 了，返回 400。目录也重新检查：不在了返回 400，不再允许返回 403。
- Every turn runs with `cli-targets.json` as it is now, and with the same other arguments as the first turn. A change counts from the next turn on. If the target or its `resume` is gone, the answer is 400. The folder is checked again too: 400 if it is gone, 403 if it is no longer allowed.
- `/show` 只有最近一轮。`extract` 是 `json-field:` 时，它按顺序给出每个 JSON 行里这个字段的文字；最后一段和前一段相同，或以前一段开头时，只给最后一段。还没有文字时，运行中是空的，结束后给原始输出。`logs/<sid>.md` 里一直是原始的 JSON 行。
- `/show` has only the latest turn. If `extract` is a `json-field:`, it gives the text of this field from every JSON line, in order. If the last text is the same as the one before it, or begins with it, only the last is given. If no line has the field, the text is empty while the command runs, and the raw output once it is over. `logs/<sid>.md` always holds the raw JSON lines.
- `/stop` 和超时先发 SIGINT，和按 Ctrl-C 一样，让 agent 存好对话、结束它自己启动的命令；3 秒后还没退出，才用 SIGTERM/SIGKILL。对话会保留，`/stop` 的回答里有 `"note": "the conversation stays: send continues it"`。要彻底结束，用 `/archive`。
- `/stop` and a timeout send SIGINT first, as Ctrl-C does, so that the agent can save the conversation and end the commands it started itself. If it is still there after 3 seconds, SIGTERM/SIGKILL follow. The conversation stays, and the answer of `/stop` has `"note": "the conversation stays: send continues it"`. To end it for good, use `/archive`.
- 同一个会话一次只跑一轮，还在跑时返回 409。paihuo 崩溃时，它启动的命令可能还在运行：结束之前 `/send` 也返回 409。`/stop` 停不了它，同样返回 409；`/archive` 只把会话隐藏起来，并在 `note` 里说明。要等它做完，或自己结束那个进程。
- A session runs one turn at a time; while one runs, the answer is 409. If paihuo crashes, the command it started may go on. Until that ends, `/send` is 409 as well. `/stop` cannot end it and is 409 too; `/archive` only hides the session and says so in `note`. Wait for the command, or end the process yourself.
- 对话存在 agent 自己的目录里。`/archive` 和 `PAIHUO_KEEP_DAYS` 都不会删除它。
- The conversation is stored by the agent, in its own folder. Neither `/archive` nor `PAIHUO_KEEP_DAYS` deletes it there.

### 在应用里接着说 / Going on in the app

有 `resume` 的目标可以再写一项 `open`：一条完整的命令，用来在 agent 自己的桌面应用里打开这段对话。示例里的 `claude` 和 `codex` 已经写好。活还是由 `cli:` 目标来做；做完一轮以后调用 `POST /open`，应用应该会到前台并显示这段对话，由你在那里接着说。`claude` 的命令和 `codex` 的链接照各自的文档写成，还没有用真实的应用试过。

A target with `resume` may also have `open`: a whole command that shows the conversation in the desktop app of the agent. `claude` and `codex` in the example have it. The work is still done by the `cli:` target. After a turn, call `POST /open`: the app should come to the front with the conversation, and you go on there. The command for `claude` and the link for `codex` come from the documentation of the apps; they have not been tried with the real apps yet.

旧的条目不会自动改。还没有 `resume` 的，先照下一节改，否则 `open` 不起作用，返回 400。给 `cli-targets.json` 里已经有 `resume` 的条目加上这一行，改完马上生效，之前的会话也能打开：

Old entries are not changed. If an entry has no `resume` yet, change it as in the next section first; without that, `open` does nothing and the answer is 400. Add this line to an entry in `cli-targets.json` that has `resume`; it counts at once, also for the sessions you have:

| 条目 / Entry | 加上这一行 / The line to add |
| --- | --- |
| `claude` | `"open": ["claude", "--desktop", "--resume", "{id}"]` |
| `codex` (macOS) | `"open": ["open", "-b", "com.openai.codex", "codex://threads/{id}"]` |

- 只在有人要求时才打开，paihuo 不会自己打开。还在跑时返回 409，归档后返回 410，目标没有 `open` 时返回 400。
- It opens only when somebody asks for it, never by itself. While a turn runs it is 409, after `/archive` 410, and 400 if the target has no `open`.
- 打开以后，对话归应用：`/send` 返回 410，因为 paihuo 看不到你在应用里做的事，而两个程序不能同时写同一段对话。这不能改回来，paihuo 重启之后也一样。`/show` 仍是 paihuo 跑的最后一轮。`/open` 可以再调用。
- From then on the conversation belongs to the app: `/send` is 410, because paihuo cannot see what you do in the app, and two programs must not write to one conversation at the same time. This cannot be taken back, and it stays so after a restart of paihuo. `/show` keeps the last turn that paihuo ran. `/open` may be called again.
- 在应用里，权限由应用决定，不再是 `args` 里写的只读。
- In the app, the rights are those of the app, no longer the read-only ones in `args`.
- `exit_code` 为 0 只表示命令成功，不表示应用已经显示出来。不为 0 时，原因在 `stderr`（命令什么都没说时，只写退出码），会话和调用之前一样，原来能 `/send` 的仍然能；命令没能启动时是 127。
- `exit_code` 0 only says that the command worked, not that the app shows the conversation. With any other code, the reason is in `stderr` (only the exit code, if the command said nothing), and the session is as it was before: if `/send` worked, it still does. 127 means that the command could not start.
- 命令 20 秒还没结束时，paihuo 结束它并返回 504，`stderr` 里是命令说过的话，它可能在等人回答。这时应用可能已经打开了对话，所以 `/send` 也返回 410。paihuo 停止时，还在运行的命令最多再等 2 秒，然后同样被结束。
- If the command has not ended after 20 seconds, paihuo ends it, and the answer is 504. `stderr` has what the command said: it may have waited for an answer. The app may have the conversation by then, so `/send` is 410 as well. When paihuo stops, a command that still runs gets 2 more seconds, then paihuo ends it in the same way.
- 按文档，`claude` 要用 Claude 订阅登录，Claude Code 不低于 2.1.285；在 Linux 上不低于 2.1.335，还要有图形桌面，通过 SSH 或在 Docker 里不行。`codex` 打开的是 ChatGPT 应用；有用户说，离开这段对话后，它可能不在侧栏里，这时可以再调用一次 `/open`。
- According to its documentation, `claude` needs a sign-in with a Claude subscription and Claude Code 2.1.285 or later; on Linux 2.1.335 or later and a graphical desktop, and it does not work over SSH or in Docker. `codex` opens the ChatGPT app; users say that the conversation may be missing in the sidebar after you leave it. Then you can call `/open` again.
- 示例里 `codex` 的命令只用于 macOS。在别的系统上它打不开应用，没有 `open` 这个命令时 `exit_code` 是 127：换成那里能打开 `codex://` 链接的命令，或者删掉这一行。
- The `codex` command in the example is for macOS only. On other systems it cannot open the app, and `exit_code` is 127 if there is no command called `open`: write one that opens `codex://` links there, or remove the line.
- 自己写的命令要马上结束，不能就是应用本身，也不能等应用退出：20 秒后，paihuo 会结束它和它启动的一切。用 systemd 时，它直接启动的应用，可能会在 paihuo 重启时一起结束。
- A command of your own has to end at once. It must not be the app itself or wait for the app to quit: after 20 seconds, paihuo ends the command and all that it started. With systemd, an app that the command starts directly may also end when paihuo restarts.
- 命令在会话的目录里运行，标准输入、标准输出和标准错误都是终端。命令结束后还在运行的程序，例如应用，paihuo 不等，也不结束。只有没打开应用时，命令才可以用 0 以外的退出码结束：不然 `/send` 仍然能用，两个程序就可能同时写同一段对话。
- The command runs in the folder of the session, with a terminal as stdin, stdout and stderr. A program that still runs when the command has ended, such as the app, is neither waited for nor ended. The command may end with a code other than 0 only if it has not opened the app: otherwise `/send` still works, and two programs may write to one conversation at the same time.
- 会话在别的机器上时，应用在那台机器的屏幕上打开。A2A 入口没有这个操作。
- If the session is on another machine, the app opens on the screen of that machine. The A2A server does not offer this.

### 给旧条目加上记忆 / Give an old entry memory

升级和 `paihuo init --refresh` 都不会改动已有的条目。以前装的 `claude` 和 `codex` 照旧能用，只是每次都从头开始。要让它们接着说，在 `cli-targets.json` 里改这几行，改完马上生效：

Neither an update nor `paihuo init --refresh` changes the entries you have. A `claude` or `codex` from before works as it did and starts afresh each time. To let them go on, change these lines in `cli-targets.json`; it counts at once:

| 条目 / Entry | 改哪里 / What to change |
| --- | --- |
| `claude` | `args` 里，在 `"{prompt}"` 前面加上 `"{session}"`；加上 `new` 和 `resume` 两行 / in `args`, put `"{session}"` before `"{prompt}"`; add the lines `new` and `resume` |
| `codex` | `args` 里，在 `"exec"` 后面加上 `"--json"`、`"--sandbox"`、`"read-only"`，在 `"{prompt}"` 前面加上 `"{session}"`；`extract` 换成 `json-field:item.text`；加上 `resume`、`session_id` 和 `error` 三行 / in `args`, put `"--json"`, `"--sandbox"`, `"read-only"` after `"exec"` and `"{session}"` before `"{prompt}"`; change `extract` to `json-field:item.text`; add the lines `resume`, `session_id` and `error` |

照抄上面示例里的写法。你自己加过的参数留着，放在 `"{session}"` 前面。改之前就有的会话没有编号，仍然不能接着说。改完看一眼 `/targets`：目标不在里面，就是这一项有地方写错了。

旧的 `codex` 条目在 Codex 信任的目录里能改文件，写了 `read-only` 就不能了。原来就让它改文件的，这里换成 `workspace-write`，见下一节。`claude` 的权限不变。

Copy them from the example above. Keep the arguments that you added yourself, before `"{session}"`. Sessions from before the change have no id and still cannot go on. Then look at `/targets`: if the target is missing there, something in the entry is wrong.

The old `codex` entry could change files in folders that Codex trusts; with `read-only` it no longer can. If you used it for that, write `workspace-write` here instead, see the next section. The rights of `claude` stay as they were.

### 能做什么，怎么放开 / What it may do, and how to allow more

示例里的 `claude`、`codex`、`codebuddy` 和 `dsh` 是用来看的：能读文件、回答问题，不能改文件。`codex` 和 `dsh` 还能运行不改动文件的命令，`claude` 和 `codebuddy` 什么命令都不能运行。

`claude` 的 `--disallowedTools` 不能省。只写 `--permission-mode` 时，你自己或项目的 Claude Code 设置里已经放行的操作（`permissions.allow`，例如 `Write` 或 `Bash(*)`），它照样会做。旧的 `claude` 条目也是这样。`codebuddy` 的 `--tools` 和 `--disallowedTools` 同样不能省。

要让它们动手，就在 `args` 里换掉权限参数，它要在 `"{session}"` 前面：

`claude`, `codex`, `codebuddy` and `dsh` in the example are there to look: they can read files and answer questions, but not change files. `codex` and `dsh` may also run commands that change nothing, `claude` and `codebuddy` no commands at all.

Keep `--disallowedTools` for `claude`. With `--permission-mode` alone it still does what the settings of Claude Code, yours or those of the project, already allow (`permissions.allow`, such as `Write` or `Bash(*)`). The old `claude` entry does so too. Keep `--tools` and `--disallowedTools` for `codebuddy` for the same reason.

To let them do more, change the arguments for the rights in `args`; they come before `"{session}"`:

| | 只看（示例）/ Only look (example) | 能动手 / May change things |
| --- | --- | --- |
| Claude | `"--permission-mode", "default"` 和 / and `"--disallowedTools", "Edit,Write,NotebookEdit,Bash,mcp__*"` | 去掉 `--disallowedTools` 和它后面的值，再换成 `"--permission-mode", "acceptEdits"`：能改、能删 `folder` 里的文件，包括用 `rm`、`mv` 这类命令；再加 `"--allowedTools", "Bash(npm test)"`，还能运行这条命令。或者 `"--permission-mode", "auto"`：由一个分类器决定每一步。你的设置里已经放行的，也都能做 / leave out `--disallowedTools` and its value, and write `"--permission-mode", "acceptEdits"`: it may change and delete files in `folder`, also with commands such as `rm` and `mv`; with `"--allowedTools", "Bash(npm test)"` it may also run this command. Or `"--permission-mode", "auto"`: a classifier decides about each step. It may also do all that your settings already allow |
| Codex | `"--sandbox", "read-only"` | `"--sandbox", "workspace-write"`：能改 `folder` 里的文件，也能在里面运行命令，这些命令默认不能联网 / it may change files in `folder` and run commands there, without network by default |
| CodeBuddy Code | `"--tools", "Read,Grep,Glob"`、`"--disallowedTools", "mcp__*"`、`"--strict-mcp-config"` 和 / and `"--permission-mode", "dontAsk"` | `"--tools", "Read,Grep,Glob,Edit,Write"` 和 `"--permission-mode", "acceptEdits"`：能改 `folder` 里的文件，不能运行命令。另外两项留着。没有试过 / `"--tools", "Read,Grep,Glob,Edit,Write"` and `"--permission-mode", "acceptEdits"`: it may change files in `folder`, but run no commands. Keep the other two. Not tried |
| DeepSeek Harness | `"--permission-mode", "read-only"` 和 / and `"--approval-policy", "never"` | `"--permission-mode", "workspace-write"`：能改 `folder` 和临时目录里的文件，也能在里面运行命令，这些命令可以联网。`folder` 是 Git worktree、又要它提交时，再加上 `"--add-dir"` 和主仓库 `.git` 的绝对路径。`danger-full-access` 则什么都不拦。`"--approval-policy", "never"` 都留着 / it may change files in `folder` and in the temporary folders, and run commands there, with network. If `folder` is a Git worktree and it should commit, add `"--add-dir"` and the absolute path of the `.git` of the main repository. `danger-full-access` stops nothing at all. Keep `"--approval-policy", "never"` in every case |

- 一轮运行时，agent 想要更多权限也问不到人：问题到不了你这里，`attention` 一直是空的，这一步直接被拒绝。结论里说缺权限时，先改 `args`，再 `/send` 让它接着做。
- During a turn the agent cannot ask a person for a permission. The question does not reach you, `attention` stays empty, and the step is simply refused. If the result says that a permission is missing, change `args` and tell it to go on with `/send`.
- 想让有的任务只看、有的能改，就写两项，例如 `claude` 和 `claude-work`。
- If some tasks should only look and others may change things, write two entries, such as `claude` and `claude-work`.
- 权限参数一定要写。不写 `--permission-mode`，Claude 就按你的设置或项目设置里的 `defaultMode` 来，那里可能允许改文件；不写 `--sandbox`，Codex 在它信任的目录里就能改文件。`dsh` 不写 `--permission-mode` 就能改 `folder` 里的文件。
- Always write the arguments for the rights. Without `--permission-mode`, Claude follows `defaultMode` in your settings or in those of the project, which may allow changes. Without `--sandbox`, Codex may change files in a folder that it trusts. Without `--permission-mode`, `dsh` may change files in `folder`.
- `--allowedTools` 和 `--disallowedTools` 后面可以跟好几个值，所以不要直接放在 `"{prompt}"` 前面，否则 prompt 也会被当成一个值。
- `--allowedTools` and `--disallowedTools` take several values, so never put them directly before `"{prompt}"`: the prompt would become one of them.
- `claude -p` 会运行项目里设置的 hooks，即使你从来没有信任过这个目录。只把它派到你信任的项目里。
- `claude -p` runs the hooks that a project has set up, even in a folder you have never trusted. Send it only to projects that you trust.

### CodeBuddy Code

`cli:codebuddy` 用的是腾讯 [CodeBuddy Code](https://www.codebuddy.ai/docs/cli/headless) 官方的非交互模式 `codebuddy -p`。示例照 2.191.9 时的官方手册写成，已在 2.191.3 上实测：能接着说，只读时改不了文件，`/stop` 后也能继续 `/send`。它更新很快，选项可能会变。

`cli:codebuddy` uses `codebuddy -p`, the official non-interactive mode of [CodeBuddy Code](https://www.codebuddy.ai/docs/cli/headless) by Tencent. The example follows the official manual as of 2.191.9 and was tried with the real 2.191.3: it goes on with a conversation, cannot change files while read-only, and continues with `/send` after `/stop`. New versions come often, so its options may change.

- 官方的 npm 包叫 `@tencent-ai/codebuddy-code`，要 Node 18.20 以上；不装 Node 可以用 `brew install Tencent-CodeBuddy/tap/codebuddy-code`。npm 上叫 `codebuddy` 和 `codebuddy-code` 的包是别的程序，却也会装上 `codebuddy` 命令；Homebrew 的 cask `codebuddy` 是编辑器。`cmd` 不要写成简称 `cbc`：Homebrew 的 formula `cbc` 是一个数学求解器。`paihuo init` 只看有没有叫 `codebuddy` 的命令，所以自己确认一下：`codebuddy --version` 会打印版本号，例如 `2.191.9`。
- The official npm package is `@tencent-ai/codebuddy-code`. It needs Node 18.20 or later; without Node, use `brew install Tencent-CodeBuddy/tap/codebuddy-code`. The packages `codebuddy` and `codebuddy-code` on npm are other programs, although they install a command `codebuddy` too; the Homebrew cask `codebuddy` is the editor. Do not write the short name `cbc` as `cmd`: the Homebrew formula `cbc` is a mathematical solver. `paihuo init` only looks for a command named `codebuddy`, so check it yourself: `codebuddy --version` prints a version, such as `2.191.9`.
- 先在终端里运行一次 `codebuddy` 并登录；也可以用 `CODEBUDDY_API_KEY`，key 来自中国站时还要 `CODEBUDDY_INTERNET_ENVIRONMENT=internal`。作为服务运行的 paihuo 看不到只写在 `~/.zshrc` 里的变量，可以写进 `~/.codebuddy/settings.json` 的 `env`。
- Run `codebuddy` once in a terminal and sign in. `CODEBUDDY_API_KEY` works too; a key of the Chinese site also needs `CODEBUDDY_INTERNET_ENVIRONMENT=internal`. When paihuo runs as a service, it does not see variables that are only in `~/.zshrc`; `env` in `~/.codebuddy/settings.json` is a place for them.
- `paihuo scan` 只看登录文件在不在，不读它：macOS 上是 `~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info`，Linux 上是 `~/.local/share` 下面的同一个文件；旁边有 `.logged-out` 就是退出了登录。手册说登录信息在系统钥匙串里，但几个公开的项目在真实的程序那里看到的都是这个文件，已在 macOS 2.191.3 上确认存在该登录文件。没有登录，但 `~/.codebuddy/settings.json` 里有 `env` 或 `apiKeyHelper`，或者有 `~/.codebuddy/models.json` 时，它报「可用」，并注明没有检查里面的 key。
- `paihuo scan` only looks whether the file of the sign-in is there, and does not read it: `~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info` on macOS, the same file below `~/.local/share` on Linux; a `.logged-out` next to it means that you have signed out. The manual says that the sign-in is in the keychain of the system, but several public projects found this file with the real program; confirmed on macOS with 2.191.3. Without a sign-in, but with `env` or `apiKeyHelper` in `~/.codebuddy/settings.json`, or with a `~/.codebuddy/models.json`, it reports the target as ready and says that it did not check the key in there.
- 它只有 `Read`、`Grep`、`Glob` 三个工具。`--strict-mcp-config` 让它不启动 MCP 服务，你自己的和项目的都不启动；`mcp__*` 再把 MCP 工具全部禁用。按手册，`-p` 不问你是否信任这个项目，所以项目里的 hooks 仍可能运行。只把它派到你信任的项目里。
- It has only the tools `Read`, `Grep` and `Glob`. `--strict-mcp-config` keeps it from starting MCP servers, yours as well as those of the project, and `mcp__*` denies every MCP tool on top of that. According to the manual, `-p` does not ask whether you trust a project, so the hooks of the project may still run. Send it only to projects that you trust.
- 手册没有写失败时的退出码。按公开的实测记录，失败时通常也是 0，所以结果多半是 `FAIL extract`。原因在 `logs/<sid>.md` 最后一行的 `errors` 或 `error` 里；这个文件是空的，就在 `logs/<sid>.stderr.log` 里。没有登录时，原因里有 `Authentication required`；对话已经不在了，是 `No conversation found`，这时要重新 `/start`。
- The manual does not say which exit code a failure has. According to public records of real runs it is usually 0 as well, so the result is mostly `FAIL extract`. The reason is in `errors` or `error` in the last line of `logs/<sid>.md` or, if that file is empty, in `logs/<sid>.stderr.log`. If you are not signed in, it has `Authentication required`. If the conversation is gone, it is `No conversation found`; then use `/start` again.
- 按手册，重新打开对话时，它会把以前的内容再打印一遍。已在 2.191.3 上实测：带着新问题 `--resume` 时只输出一条新的 `result`，不会重复旧回答。
- According to the manual, it prints what came before once more when it opens a conversation again. Confirmed on 2.191.3: resuming with a new message prints only one new `result` line and does not replay earlier answers.
- `/show` 只有最后的回答，运行时是空的。对话存在 `~/.codebuddy/projects`。
- `/show` has only the final answer, and nothing while the command runs. The conversations are in `~/.codebuddy/projects`.
- 按手册，它也能作为 ACP agent 运行，已在 2.191.3 上试过只读与重启后续聊，暂未放进示例配置；要试就加进 `acp-targets.json`：`{"name": "codebuddy", "cmd": "codebuddy", "args": ["--acp", "--tools", "Read,Grep,Glob", "--disallowedTools", "mcp__*", "--strict-mcp-config", "--permission-mode", "default"], "permission": "readonly"}`。
- According to the manual it can also run as an ACP agent. Tried on 2.191.3 (read-only and reload after restart worked), not in the example config yet; to try it, add this to `acp-targets.json`: `{"name": "codebuddy", "cmd": "codebuddy", "args": ["--acp", "--tools", "Read,Grep,Glob", "--disallowedTools", "mcp__*", "--strict-mcp-config", "--permission-mode", "default"], "permission": "readonly"}`.

### DeepSeek Harness

`cli:dsh` 用的是 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) 官方的一次性模式 `dsh headless`。它还是开发者预览版，选项可能会变。示例按 0.3.0-rc.4 写成，用桌面版自带的 0.2.2-rc.5 真的跑过：能接着说，只读时改不了文件。更早的版本可能没有这些权限参数，会报错退出。

`cli:dsh` uses `dsh headless`, the official one-shot mode of [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness). It is a developer preview, so its options may change. The example is written for 0.3.0-rc.4, and was tried with the real 0.2.2-rc.5 that comes with the desktop app: it goes on with a conversation, and cannot change files while it is read-only. Earlier versions may not have these arguments for the rights and end with an error.

- 官方的 npm 包叫 `@deepseek-ai/dsh`，要 Node 24.22.3 以上的 24.x，或 26.13.1 以上；桌面版也能装上 `dsh` 命令。npm 和 PyPI 上叫 `dsh` 或 `deepseek-harness` 的包，还有 Homebrew 的 formula `dsh`（Dancer's shell），都是别的程序，不要装错；Homebrew 的 cask `deepseek-harness` 是官方桌面版。`paihuo init` 只看有没有叫 `dsh` 的命令，所以自己确认一下：`dsh --version` 只打印一个版本号，例如 `0.3.0-rc.4`。
- The official npm package is `@deepseek-ai/dsh`. It needs Node 24.x from 24.22.3 on, or 26.13.1 and later; the desktop app can install the command `dsh` too. The packages `dsh` and `deepseek-harness` on npm and PyPI, and the formula `dsh` on Homebrew (Dancer's shell), are other programs; do not take one of those. The Homebrew cask `deepseek-harness` is the official desktop app. `paihuo init` only looks for a command named `dsh`, so check it yourself: `dsh --version` prints nothing but a version, such as `0.3.0-rc.4`.
- 它要一个 API key：在 `~/.dsh/.env` 里写一行 `DEEPSEEK_API_KEY=…`，再 `chmod 600 ~/.dsh/.env`。在 `~/.dsh/settings.yaml` 里配了别的模型服务时，用那一家的 key，不需要这一行。在网页或桌面版里登录过、存过 key，`headless` 默认都不用。没有 key 时结果是 `FAIL exit 1`，原因里有 `no API key`。
- It needs an API key: put a line `DEEPSEEK_API_KEY=…` into `~/.dsh/.env`, then `chmod 600 ~/.dsh/.env`. If you have set up another provider in `~/.dsh/settings.yaml`, it takes the key of that one, and this line is not needed. By default `headless` uses neither a login nor a key that you saved in its web page or desktop app. Without a key the result is `FAIL exit 1` with `no API key` in the reason.
- `folder` 里的 `.env` 先于 `~/.dsh/.env`：里面有 `DEEPSEEK_API_KEY` 就用那一个；里面有 `DEEPSEEK_BASE_URL`、代理或 `PATH` 时，它拒绝启动。没能启动的原因在 `logs/<sid>.stderr.log`。
- A `.env` in `folder` comes before `~/.dsh/.env`: a `DEEPSEEK_API_KEY` in it is the one that is used, and with `DEEPSEEK_BASE_URL`, a proxy or `PATH` in it, `dsh` refuses to start. Why it did not start is in `logs/<sid>.stderr.log`.
- `read-only` 只管文件的改动：它运行的命令仍能读你能读的所有文件，也能联网。你给它加的 MCP 服务不受这个限制。
- `read-only` is only about changes to files: the commands it runs can still read every file that you can read, and use the network. MCP servers that you add to it are not held back at all.
- `/show` 里除了回答，还有它的思考过程。对话存在 `~/.dsh/sessions`，它自己不会删除。
- `/show` has its reasoning as well as its answers. The conversations are in `~/.dsh/sessions`; it never deletes them itself.

---

## 不用 Vibe Island / Without Vibe Island

Vibe Island 不是必需的。没有装它时，`/health` 里的 `island` 是 `missing`，其他目标照常工作。Island 能启动的 agent，paihuo 也可以直接启动：

Vibe Island is optional. Without it, `island` in `/health` is `missing`, and all other targets work as usual. The agents that Island can start can also be started by paihuo directly:

| Island 目标 / Island target | 直接目标 / Direct target | |
| --- | --- | --- |
| `auto-claude` | `cli:claude`，`args` 里写上能动手的权限 / `cli:claude`, with the rights to change things in `args` | 在示例配置里 / in the example config |
| `auto-codex` | `cli:codex`，同上 / `cli:codex`, likewise | 在示例配置里 / in the example config |
| `antigravity-launch` | `acp:antigravity` | 没有试过，见下文 / not tried, see below |
| Hermes 的两个目标 / the two of Hermes | `acp:hermes` | 没有试过，见下文 / not tried, see below |

只有 Island 才有的：`/usage`、`/earlier`、`/find`、`/tasks`、`/inbox`、`/resume`、`/restart`，用 `steer` 在运行中插话，每次任务单独选 `model` 和 `effort`（直接目标要写成两项），能问到你的权限问题，前面各轮的文字（直接目标的 `/show` 只有最近一轮），以及你自己在终端或应用里开始的会话。Island 里的旧对话不会搬到直接目标里。

Only Island has `/usage`, `/earlier`, `/find`, `/tasks`, `/inbox`, `/resume` and `/restart`, `steer` for a word during a turn, `model` and `effort` for a single task (a direct target needs two entries for that), permission questions that reach you, the text of earlier turns (`/show` of a direct target has only the latest), and the sessions that you began yourself in a terminal or an app. Old Island conversations do not move over to the direct targets.

下面两项是照它们的文档写的，**没有试过**，所以不在示例配置里。要用就加进 `acp-targets.json`：

The next two entries are written from the documentation of these tools and were **not tried**, so they are not in the example config. To use them, add them to `acp-targets.json`:

```json
[
  {"name": "hermes", "cmd": "hermes", "args": ["acp"], "permission": "work"},
  {"name": "antigravity", "cmd": "agy", "args": ["acp"], "permission": "work"}
]
```

- 先自己检查一遍：派一句「记住这个词：李子」，重启 paihuo，再 `/send`「是哪个词？」。然后让它运行 `sleep 120`，用 `/stop` 停下，在 `ps` 里看这条命令是不是也结束了。
- Check each one yourself first: start with "Remember the word plum", restart paihuo, then `/send` "Which word?". After that let it run `sleep 120`, use `/stop`, and look in `ps` whether that command has ended too.
- `work` 会同意它们的每一个权限请求。只想让它们看，就写 `readonly`，见「权限两档」。
- `work` agrees to every permission request they send. If they should only read, write `readonly`, see "Two permission tiers".
- Antigravity 要 `agy` 1.6.1 或更新的版本。
- Antigravity needs `agy` 1.6.1 or later.
- 装过旧版桌面应用的 Mac 上，`agy` 可能打开那个应用。先运行 `agy acp --help`，看它是不是命令行程序。
- On a Mac that had the older desktop app, `agy` may open that app. Run `agy acp --help` first to see whether it is the command-line program.
- 按文档，两个都能重新打开结束了的会话，见「ACP 配置」。
- According to the documentation, both can open a session again after its end, see "ACP config".
- `hermes acp` 只是连到 Hermes 的后台网关，真正做事的是网关。paihuo 崩溃时，做到一半的那一轮会在那里继续，paihuo 看不到：先在 Hermes 里看它结束了没有，再 `/send`。
- `hermes acp` only connects to the background gateway of Hermes, which does the work. If paihuo crashes, a turn that was under way goes on there, and paihuo does not see it: look in Hermes whether it has ended before you `/send`.

---

## A2A 目标 / A2A targets

凡是用 [A2A 协议](https://a2a-protocol.org)提供 JSON-RPC 接口的 agent，都可以作为 `a2a:<name>` 派活，用法与 ACP / CLI 目标相同：`/start`、`/wait`、`/show`，结论行也是 `RESULT:`。

Any agent that offers a JSON-RPC interface over the [A2A protocol](https://a2a-protocol.org) can be a target named `a2a:<name>`. It is used like an ACP or CLI target: `/start`, `/wait`, `/show`, and the same `RESULT:` line.

复制示例，换成你自己的 agent：

Copy the example and replace its entries with your own agents:

```bash
cp a2a-targets.example.json a2a-targets.json
```

```json
[
  {"name": "echo", "url": "http://127.0.0.1:41241/"},
  {"name": "research-box", "url": "https://research-box.example.ts.net/",
   "token_file": "~/.config/paihuo/research-box.token", "timeout": 1800}
]
```

```bash
curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"target": "a2a:echo", "text": "hello", "report": true}' http://127.0.0.1:8977/start
```

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `name` | 目标名，`/start` 里写 `a2a:<name>` / the name; `/start` takes `a2a:<name>` |
| `url` | 对方的地址，`http` 或 `https`。Agent Card 在它后面的 `/.well-known/agent-card.json`（找不到时试旧地址 `/.well-known/agent.json`）；以 `.json` 结尾时，它就是 Agent Card 的地址。请求总是发往这里的协议、主机和端口，接口的路径则取自 Agent Card。不能带用户名、密码或 `#` / the address of the agent, `http` or `https`. The Agent Card is at `/.well-known/agent-card.json` below it, or else at the older `/.well-known/agent.json`; an address that ends in `.json` is that of the card itself. Requests always go to the scheme, host and port given here, but the path of the interface comes from the Agent Card. It may not hold a user name, a password or `#` |
| `token_env` | 可选，存有 Bearer token 的环境变量名。paihuo 启动本机的 agent 和命令时，不会把这个变量传给它们 / optional, the name of an environment variable that holds the Bearer token. paihuo does not pass this variable on to the local agents and commands that it starts |
| `token_file` | 可选，存有 token 的文件，取第一行；可以以 `~` 开头，相对路径从 `paihuo.py` 所在目录算起 / optional, a file with the token in its first line; it may begin with `~`, and a relative path starts at the folder of `paihuo.py` |
| `timeout` | 可选，一轮的秒数上限，1 到 86400，默认 600 / optional, the limit for one turn in seconds, from 1 to 86400, 600 by default |
| `allow_http` | 可选，设为 `true` 才会把 token 用 `http` 发到别的机器。只在网络本身已加密（例如 Tailnet）时使用 / optional; only `true` lets the token go to another machine over `http`. Use it only if the network itself is encrypted, such as a tailnet |

`token_env` 和 `token_file` 最多写一个。token 不能直接写进配置：带 `token` 字段的条目会被跳过，启动时在 stderr 说明。其他字段无效的条目也会跳过。用 launchd 时，它不会带上终端里的环境变量，用 `token_file` 更方便；请把文件权限设为 `0600`。

Use at most one of `token_env` and `token_file`. The token itself does not belong in the config: an entry with a `token` field is skipped, and stderr says so at start. An entry with any other bad field is skipped too. launchd does not pass on the environment of your terminal, so `token_file` is easier there. Give the file mode `0600`.

### 一轮怎么进行 / How a turn works

- `/start` 先读 Agent Card（限时 10 秒），选好接口后立刻返回 `sid`。优先用 A2A 1.0，其次是别的 1.x，再次是 0.3。
- `/start` first reads the Agent Card (it allows 10 seconds for that), chooses an interface, and returns the `sid`. It prefers A2A 1.0, then another 1.x, then 0.3.
- paihuo 每隔 1 到 10 秒查一次任务，直到结束。对方也可以一直不回答，等做完再答，时限仍是 `timeout`。
- paihuo asks for the task every 1 to 10 seconds until it is over. An agent may also hold the request until it has finished; the limit is still `timeout`.
- `/send` 继续同一段对话，是否记得前面的内容取决于对方。运行中返回 409，`/stop` 或 `/archive` 之后返回 410。
- `/send` continues the conversation; what the agent remembers is up to the agent. While a turn runs it is 409, after `/stop` or `/archive` 410.
- `/show` 里先是对方的输出，后面是它完成时附带的说明；`RESULT:` 行写在哪一处都有效。
- `/show` has the output of the agent, followed by the message it ended with. A `RESULT:` line counts in either of them.
- 对方提问时，会话变成 `waiting_for_input`，出现在 `/pending` 里，问题在 `/show` 里，用 `/send` 回答。
- If the agent asks something, the session becomes `waiting_for_input` and appears in `/pending`. The question is in `/show`; answer it with `/send`.
- 如果对方没有收下回答（连不上，返回 429 或 503，或者返回跳转或其他 4xx 而没有 JSON-RPC 错误），这一轮算失败，但问题留在 `/pending` 里，可以再 `/send` 一次。以其他方式失败之后，下一次 `/send` 是一个新任务。
- If the agent did not take the answer (no connection, 429 or 503, or a redirect or another 4xx without a JSON-RPC error), the turn fails, but the question stays in `/pending` and can be answered again. After any other failure the next `/send` is a new task.
- `/stop` 请对方取消任务，最多等几秒，然后结束会话。对方没有确认时，`/show` 的最后一行会写明，它可能还在运行。
- `/stop` asks the agent to cancel the task, waits a few seconds at most, and ends the session. If the agent did not confirm that, the last line of `/show` says so; it may still be working.

### 试过的 agent / Agents that were tried

| 对方 / Agent | 协议版本 / Protocol | 试过什么 / What was tried |
| --- | --- | --- |
| 用官方 Python SDK（a2a-sdk 1.4.1）写的服务 / servers written with the official Python SDK (a2a-sdk 1.4.1) | 1.0、0.3 | 直接回答、分段写出的回答、运行数秒到 4 分钟的任务、失败、提问和回答（包括对方暂时连不上之后再答）、以 Message 回答、`/send`、`/stop`、Bearer token / a plain answer, an answer written in pieces, tasks of several seconds up to 4 minutes, a failure, a question and its answer (also a second try after the agent could not be reached), an answer as a Message, `/send`, `/stop`, a Bearer token |
| paihuo 自己的 A2A 入口 / the A2A server of paihuo itself | 1.0 | 派给 ACP 和 CLI 目标：完成、失败、`/send`、`/stop` / tasks to ACP and CLI targets: success, failure, `/send`, `/stop` |

其他 agent 还没有试过，包括示例里的 Hermes。

Other agents have not been tried, the Hermes of the example included.

### 失败原因 / Failure reasons

`/start` 在派出任务之前失败时返回 502，`error` 是 `a2a start failed`，原因在 `stderr`，不会留下会话。例如连不上、没有 Agent Card、没有 1.x 或 0.3 的 JSON-RPC 接口、缺少 token。`/send` 不再读 Agent Card，只有 token 这时已读不到或不能用，才返回 502 和 `a2a send failed`；目标已从配置里删除，或换到了别的主机时，返回 410 和 `a2a target is gone`。已有 4 轮在运行时，两者都返回 429。

If `/start` fails before the task is sent, it returns 502 with `a2a start failed` as `error` and the reason in `stderr`, and leaves no session. Examples: no connection, no Agent Card, no JSON-RPC interface of version 1.x or 0.3, no token. `/send` does not read the Agent Card again: it returns 502 with `a2a send failed` only if the token can no longer be read or used, and 410 with `a2a target is gone` if the target was removed from the config or now names another host. With 4 turns running, both return 429.

任务派出之后的失败写在 `result` 里，一行，最多 300 个字符：

A failure after the task was sent is in `result`, one line of at most 300 characters:

| `result` | 何时 / When |
| --- | --- |
| `FAIL <原因>` | 对方的任务失败。原因取对方的说明，没有时取输出的最后一行 / the task failed. The reason is what the agent says about it, or else the last line of its output |
| `FAIL rejected: <原因>` | 对方拒绝了任务 / the agent rejected the task |
| `FAIL auth required: <原因>` | 对方要求另外登录；paihuo 会请它取消任务 / the agent wants another login; paihuo asks it to cancel the task |
| `FAIL canceled by the remote agent` | 任务在对方那里被取消 / the task was canceled on the other side |
| `FAIL <消息> (-32603)` | 对方返回 JSON-RPC 错误，括号里是错误码 / the agent returned a JSON-RPC error, with its code |
| `FAIL auth rejected (HTTP 401)` | token 缺少或不对，也可能是 403 / the token is missing or wrong; 403 is possible too |
| `FAIL HTTP 503` | 其他 HTTP 错误 / another HTTP error |
| `FAIL redirect to another address is not followed (HTTP 302)` | paihuo 不跟随跳转，请把 `url` 改成最终地址 / paihuo follows no redirects; put the final address into `url` |
| `FAIL cannot connect: <原因>` | 连不上，或证书有问题 / no connection, or a problem with the certificate |
| `FAIL no answer: <原因>; the remote agent may still be working` | 发出请求之后连接断了 / the connection broke after the request had gone out |
| `FAIL invalid answer: <原因>` | 回答不是 JSON，或不符合 A2A / the answer is not JSON, or not A2A |
| `FAIL the remote agent no longer knows the task` | 对方已经没有这个任务，例如它重启过 / the agent has lost the task, for example after a restart |
| `FAIL timeout after 600s` | 超过了 `timeout`；paihuo 会请对方取消任务 / longer than `timeout`; paihuo asks the agent to cancel the task |
| `FAIL paihuo cannot write: <原因>` | paihuo 写不了自己的文件，例如磁盘已满；paihuo 会请对方取消任务 / paihuo cannot write its own files, for example on a full disk; it asks the agent to cancel the task |
| `FAIL paihuo stopped`、`FAIL paihuo restarted` | paihuo 停止或重启时，这一轮还没结束 / paihuo stopped or restarted during the turn |

查询任务时，如果连接断开、返回 429 或 5xx，paihuo 会再试，连续 6 次失败才算失败。对方 30 秒没有回答不算在内，它可能正忙：paihuo 会再问，每次多等一些，直到 `timeout`。派任务的消息不会重发，以免任务运行两次；只有对方以 `-32602` 拒绝第一条消息里由 paihuo 生成的 `contextId` 时，才去掉它再发一次。

When paihuo asks for a task and the connection breaks, or the answer is 429 or 5xx, it tries again; the 6th failure in a row counts. No answer within 30 seconds is not such a failure, because the agent may be busy: paihuo asks again and waits longer each time, until `timeout`. It does not repeat the message with the task, which could run twice. The one exception: if the agent refuses the first message with `-32602`, paihuo sends it once more without the `contextId` it had made up.

### 限制 / Limits

- 只用 JSON-RPC，不支持 gRPC 和 HTTP+JSON，不用流式输出和推送通知。
- JSON-RPC only: no gRPC, no HTTP+JSON, no streaming, no push notifications.
- 只发送文字。回答里的文件只列出名字和类型，不会下载；结构化数据以 JSON 文字显示。
- It sends only text. Files in an answer are listed by name and type and are not downloaded; structured data is shown as JSON text.
- 只支持 Bearer token，不支持 OAuth 等其他登录方式，也不检查 Agent Card 的签名。
- Bearer tokens only: no OAuth or other ways to log in. Signatures of Agent Cards are not checked.
- 不使用代理设置（`HTTP_PROXY` 等）。`https` 证书必须有效，不能关闭检查。
- Proxy settings such as `HTTP_PROXY` are not used. An `https` certificate has to be valid; the check cannot be turned off.
- 一次回答最大 5 MB，超出算失败；`/show` 的日志最多保留 2 MB 文字，`result` 最多 4000 个字符。
- One answer may have up to 5 MB, more is a failure. The log for `/show` keeps up to 2 MB of text, and `result` up to 4000 characters.
- 对方分段写出的文字会接起来，条件是在同一个 artifact 或消息里，并且至少有一处段与段之间是空格或换行；否则每段各占一行。不同的 artifact 之间总是空一行。
- Text that the agent writes in pieces is joined if the pieces are in one artifact or message and at least two of them meet at a space or a line break. Otherwise each piece gets its own line. Different artifacts are always separated by an empty line.
- paihuo 重启后不会接着等原来的任务，它可能还在对方那里运行。
- After a restart paihuo does not go back to a task that was running; it may still run on the other side.

---

## 插件 / Plugins

插件给 paihuo 加新的目标，不用改 `paihuo.py`。它是一个文件夹，里面有一个小程序和一份说明 `plugin.json`。目标写成 `<插件名>:<目标>`，例如 `echo:plain`；`/start`、`/wait`、`/show`、`/send`、`/stop`、`/archive`、MCP 和多台机器都能用。想自己写一个，看 [`docs/plugins.md`](docs/plugins.md)。

A plugin adds new targets to paihuo without a change to `paihuo.py`. It is a folder with a small program and a description, `plugin.json`. Its targets are named `<plugin>:<target>`, such as `echo:plain`, and work with `/start`, `/wait`, `/show`, `/send`, `/stop`, `/archive`, MCP and several machines. To write one, read [`docs/plugins.md`](docs/plugins.md).

仓库里带了一个 [`examples/webhook`](examples/webhook/README.md)：把任务发给只有一个网址的服务，例如飞书 Aily、Dify、Coze、n8n、Make，或公司自己写的机器人，再把回答拿回来。

One comes with this repo: [`examples/webhook`](examples/webhook/README.md) sends a task to a service that has only a web address, such as Feishu Aily, Dify, Coze, n8n, Make or a robot of your company, and brings back the answer.

**插件不是在沙箱里运行。** 它以你的用户身份运行，能读写你的文件，包括 `api-key.txt`。只安装你信任的，启用之前先看看它的代码。

**A plugin does not run in a sandbox.** It runs as your user and can read and change your files, `api-key.txt` included. Install only what you trust, and look at its code before you enable it.

**1. 复制 / Copy.** 把插件的文件夹复制到 `plugins/<插件名>/`，名字要和 `plugin.json` 里的 `name` 一样。下面用仓库里的示例：

Copy the folder of the plugin to `plugins/<name>/`, with the `name` from its `plugin.json`. Here with the example of this repo:

```bash
mkdir -p plugins
cp -R examples/plugin-echo plugins/echo
```

**2. 启用 / Enable.** 放在文件夹里的插件不会运行，写进 `plugins.json` 才启用。改动立即生效，不用重启：

A plugin that only lies in the folder never runs. List it in `plugins.json` to enable it. A change counts at once, without a restart:

```json
[
  {"name": "echo", "permission": "readonly"}
]
```

`permission` 必须写，是 `work` 或 `readonly`，由你决定，见「权限两档」。`timeout` 可选，是一轮的最长秒数，规则同 ACP。同一个名字写了两次时，这个插件不能用。

`permission` is required: `work` or `readonly`. It is your decision, see "Two permission tiers". `timeout` is optional: the limit for one turn in seconds, as for ACP. If a name is listed twice, that plugin cannot be used.

**3. 看看能不能用 / See whether it works.** `/targets` 里多了它的目标，响应还带 `"plugins": {"echo": "ok"}`。不能用时，这里写的是原因，`/start` 返回 400 `plugin cannot be used`，原因在 `stderr`。

`ok` 只表示 `plugin.json` 和 `plugins.json` 没有问题。程序起不来时，`/start` 返回 502，原因在 `stderr`。没有写进 `plugins.json` 的插件，`plugins` 里也没有它。`plugins.json` 本身写错时，例如多了一个逗号，所有插件都不能用，响应里没有 `plugins`，原因写在 paihuo 自己的 stderr 里。这两种情况下，`/start` 会把目标交给 Island，返回的错误和插件无关。

`/targets` now lists its targets, and the response has `"plugins": {"echo": "ok"}`. If a plugin cannot be used, the reason stands there instead, and `/start` returns 400 `plugin cannot be used` with the reason in `stderr`.

`ok` only means that `plugin.json` and `plugins.json` are fine. If the program does not start, `/start` returns 502 with the reason in `stderr`. A plugin that is not listed in `plugins.json` is not in `plugins` either. If `plugins.json` itself is broken, by one comma too many for example, no plugin can be used, the response has no `plugins`, and paihuo writes the reason to its own stderr. In both cases `/start` passes the target on to Island, and the error it returns has nothing to do with the plugin.

```bash
KEY=$(cat api-key.txt)
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8977/targets
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8977/start \
  -d '{"target": "echo:plain", "text": "hello"}'
```

要知道的：

- **会话。** 插件的会话就是 ACP 会话：`sid` 以 `acp-` 开头，占 ACP 的 4 个名额，空闲 15 分钟后结束，120 秒没有输出算失败。结束后能不能接着 `/send`，看插件支不支持，见「ACP 配置」。
- **插件自己的规则。** 有的插件只做一轮，之后 `/send` 返回 400。有的限制同时几个会话，多出来的返回 429 `<插件名> concurrency limit`；空闲的会话也算，能重新打开的和批派的除外，所以用完就 `/stop`。
- **它能得到什么。** 只有任务、目标名，和它声明过的 `folder`、`model`、`effort`；会返回文件的插件，还有这个会话的文件夹的路径。环境变量只有 `PATH`、`HOME` 这类基本的，加上它在 `plugin.json` 的 `env` 里写明的；`a2a-targets.json` 和 `nodes.json` 用的 token 变量不会给它。paihuo 不会把自己的密钥和端口告诉它，但它能自己去读文件。
- **插件要的环境变量**，要设在启动 paihuo 的环境里，然后重启 paihuo：在终端里写在命令前面，用 launchd 时加进 plist 的 `EnvironmentVariables`，用 systemd 时加一行 `Environment=`。
- **文件。** 有的插件会返回文件。它们在 `logs/files/<sid>/` 里，`/show` 的 `files` 是它们的绝对路径，和会话的日志一起清理。paihuo 在插件返回文件时检查路径，不是在你打开时；之后插件还能改动或换掉它。
- **更新和停用。** paihuo 不下载，也不自动更新。更新就是删掉旧文件夹，复制新的；停用就是从 `plugins.json` 里删掉。正在进行的会话不受影响，要结束就 `/stop`；已经结束的不能再打开，返回 410 `acp target is gone`。
- **A2A 入口**只提供 ACP 和 CLI 目标，不提供插件。

Good to know:

- **Sessions.** A session with a plugin is an ACP session: its `sid` begins with `acp-`, it takes one of the 4 ACP slots, it ends after 15 idle minutes, and 120 seconds without output are a failure. Whether `/send` can go on after the end depends on the plugin, see "ACP config".
- **Rules of its own.** Some plugins take a single turn; after that `/send` returns 400. Some limit how many sessions there may be at a time; one more is a 429 `<plugin> concurrency limit`. Idle sessions count too, unless they can be opened again or come from a batch, so `/stop` a session when you are done.
- **What it gets.** Only the task, the name of the target, and those of `folder`, `model` and `effort` that it declares; a plugin that hands back files also gets the path of the folder of its session. Of the environment it gets basic variables such as `PATH` and `HOME`, and those that its `plugin.json` names in `env`; never the token variables of `a2a-targets.json` and `nodes.json`. paihuo does not tell it its own key or port, but the plugin can read files by itself.
- **Variables that a plugin needs** have to be set in the environment that paihuo is started with; then restart paihuo. In a terminal, write them in front of the command; with launchd, add them to `EnvironmentVariables` in the plist; with systemd, add a line `Environment=`.
- **Files.** Some plugins hand back files. They are in `logs/files/<sid>/`, `files` of `/show` has their absolute paths, and they are cleaned up with the logs of the session. paihuo checks the path when the plugin hands a file back, not when you open it; the plugin can still change or replace it later.
- **Update and disable.** paihuo downloads nothing and updates nothing. To update, delete the old folder and copy the new one; to disable, delete the entry in `plugins.json`. Running sessions go on; `/stop` ends them. One that has ended cannot be opened again: 410 `acp target is gone`.
- **The A2A server** offers ACP and CLI targets only, no plugins.

检查一个插件，不用启用它，也不用启动 paihuo（插件的程序会运行）：

To check a plugin without enabling it and without a running paihuo (the program of the plugin does run):

```bash
python3 paihuo.py --check-plugin plugins/echo --prompt "hello"
```

---

## 多台机器 / Several machines

每台机器运行自己的 paihuo。你平时用的那台叫入口，其他的叫节点。在入口的 `nodes.json` 里写上节点，入口就会列出它们的目标，也能派活给它们。例如在 Mac 上派给 `tokyo/cli:codex`，任务在 tokyo 那台机器上运行；之后的 `/wait`、`/show`、`/send`、`/stop`、`/archive` 仍然在 Mac 上调用。

Every machine runs its own paihuo. The one you use is the entry, the others are its nodes. Put the nodes into `nodes.json` on the entry, and the entry lists their targets and can send them tasks. For example, a task sent to `tokyo/cli:codex` on your Mac runs on the machine tokyo. You still call `/wait`, `/show`, `/send`, `/stop` and `/archive` on the Mac.

> **谁有节点的密钥，谁就能在那台机器上运行命令**，也能读写那个用户的文件。入口存有所有节点的密钥，所以能用入口的人和 agent，也能用所有节点。只连接你自己的、信任的机器。
>
> **Whoever has the key of a node can run commands on that machine**, and read and change the files of its user. The entry holds the keys of all its nodes, so every person and agent that can use the entry can use all nodes. Connect only machines that are yours and that you trust.

### 1. 接通 / Connect

paihuo 只监听 `127.0.0.1`，别的机器不能直接连上它。用下面两种方法之一，不要把端口开到公网。

paihuo listens on `127.0.0.1` only, so other machines cannot reach it directly. Use one of these two ways, and never open the port to the internet.

**Tailscale Serve**，在节点上运行。`url` 是 `status` 显示的 `https://` 地址：

**Tailscale Serve**, on the node. The `url` is the `https://` address that `status` shows:

```bash
tailscale serve --bg 8977
tailscale serve status
```

**SSH 隧道**，在入口上运行，并让它一直开着。`tokyo` 换成你用 SSH 登录节点时写的名字。`url` 是 `http://127.0.0.1:8978/`；每个节点用一个不同的本机端口：

**SSH tunnel**, on the entry; keep it running. Replace `tokyo` with the name you use to log in to the node with SSH. The `url` is `http://127.0.0.1:8978/`; use another local port for each node:

```bash
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -L 8978:127.0.0.1:8977 tokyo
```

### 2. 配置 / Configure

在入口上，把节点的密钥存成只有你能读的文件，再复制示例，换成你自己的机器。路径换成节点上 paihuo 的位置：

On the entry, store the key of the node in a file that only you can read. Then copy the example and replace its entries with your own machines. Replace the path with that of paihuo on the node:

```bash
mkdir -p ~/.config/paihuo
(umask 077; ssh tokyo 'cat Projects/paihuo/api-key.txt' > ~/.config/paihuo/tokyo.key)
cp nodes.example.json nodes.json
```

```json
[
  {"name": "tokyo", "url": "https://tokyo.example.ts.net/",
   "token_file": "~/.config/paihuo/tokyo.key"}
]
```

| 字段 / Field | 含义 / Meaning |
| --- | --- |
| `name` | 节点名：字母、数字、`-`、`_`，以字母或数字开头，最多 32 个字符。重名时只用第一个 / the name of the node: letters, digits, `-` and `_`, beginning with a letter or a digit, at most 32 characters. If a name is used twice, the first entry counts |
| `url` | 节点的地址，`http` 或 `https`。请求只发往这里的协议、主机和端口。不能带用户名、密码、`?` 或 `#` / the address of the node, `http` or `https`. Requests go only to the scheme, host and port given here. It may not hold a user name, a password, `?` or `#` |
| `token_file` | 存有节点密钥的文件，取第一行；可以以 `~` 开头，相对路径从 `paihuo.py` 所在目录算起 / a file with the key of the node in its first line; it may begin with `~`, and a relative path starts at the folder of `paihuo.py` |
| `token_env` | 或者，存有密钥的环境变量名。paihuo 启动本机的 agent 和命令时，不会把这个变量传给它们 / or the name of an environment variable that holds the key. paihuo does not pass this variable on to the local agents and commands that it starts |
| `allow_http` | 可选，设为 `true` 才会把密钥用 `http` 发到别的机器。SSH 隧道的地址在本机，不需要它 / optional; only `true` lets the key go to another machine over `http`. An SSH tunnel has an address on this machine and does not need it |

`token_file` 和 `token_env` 必须写一个，也只能写一个。密钥不能直接写进配置：带 `token` 或 `key` 字段的条目会被跳过，并在 stderr 说明。其他字段无效的条目也会跳过。改了 `nodes.json` 不用重启。每台机器用自己的密钥，不要把同一个 `api-key.txt` 复制到几台机器上：入口不会把自己的密钥发往别的机器的地址。

Exactly one of `token_file` and `token_env` is needed. The key itself does not belong in the config: an entry with a `token` or `key` field is skipped, and stderr says so. An entry with any other bad field is skipped too. A change of `nodes.json` needs no restart. Every machine has a key of its own. Do not copy one `api-key.txt` to several machines: the entry never sends its own key to the address of another machine.

然后在入口上试一下：

Then try it on the entry:

```bash
KEY=$(cat api-key.txt)
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8977/targets
curl -s -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"target": "tokyo/cli:codex", "folder": "~/code/app", "text": "hello", "report": true}' \
  http://127.0.0.1:8977/start
```

### 用法 / How it works

- 节点的目标写成 `<node>/<target>`，会话写成 `<node>/<sid>`。第一个 `/` 前面是配置里的节点名时，请求就发给那个节点，其他用法不变。
- A target of a node is `<node>/<target>`, a session `<node>/<sid>`. If the part before the first `/` is the name of a node in the config, the request goes to that node. All else works as before.
- `folder` 是节点上的路径，`~` 是节点上的用户目录，能不能用由节点的 `PAIHUO_FOLDERS` 决定。paihuo 不在机器之间复制文件。
- `folder` is a path on the node, and `~` is the home directory there. `PAIHUO_FOLDERS` of the node decides whether it can be used. paihuo copies no files between machines.
- `run` 只记在入口上，不发给节点，所以 `/wait?run=` 可以一起等几台机器上的活。
- `run` is recorded on the entry and not sent to the node, so `/wait?run=` can wait for tasks on several machines together.
- `/targets`、`/sessions`、`/pending` 先列出本机的行，再按配置的顺序列出各节点的行。节点的行多一个 `node` 字段；会话还有 `run`，和 `mine` 一样按入口的记录填写。`target` 和 `agent` 是节点上的名字，不带节点名。
- `/targets`, `/sessions` and `/pending` list the rows of this machine first, then those of the nodes in the order of the config. A row of a node has `node` as well. A session also has `run`, which comes from the records of the entry, as `mine` does. `target` and `agent` are the names used on the node, without its name.
- 这三个接口同时询问所有节点，最多等 5 秒。响应里的 `nodes` 写明每个节点的情况，例如 `{"tokyo": "ok"}`，没有回答的写原因。
- These three routes ask all nodes at the same time and wait 5 seconds at most. `nodes` in the response says how each one is, such as `{"tokyo": "ok"}`, or why it gave no answer.
- `/wait` 会一直等到你给的 `timeout`，节点暂时连不上不会中断；到时间仍连不上，才返回下面的错误。节点连得上但不出声时，最多会比 `timeout` 多等 3 秒。如果节点只是最后一次没来得及回答（例如它的 Island 很慢），就返回它上一次说的状态，`timed_out` 是 `true`；它还一次都没有回答过，就返回 504。任务不受影响，再调用一次 `/wait` 即可。用 `run=` 时，没有回答的节点上的会话 `activity` 是 `null`，`error` 写原因，不算完成；节点已从 `nodes.json` 删掉的会话也一样，`error` 是 `node is gone`；节点已经没有的会话记为 `missing`。
- `/wait` goes on until your `timeout`, even if the node cannot be reached for a moment. Only if it still cannot be reached then, the answer is an error from the table below. A node that can be reached but stays silent may add up to 3 seconds to your `timeout`. If only its last answer is late, for example because its Island is slow, you get the state that it gave before, and `timed_out` is `true`. If it has not given any answer yet, you get a 504. The task goes on in both cases: call `/wait` again. With `run=`, a session whose node does not answer has `null` as `activity` and the reason in `error`, and does not count as finished. The same holds if the node was removed from `nodes.json`; `error` is then `node is gone`. A session that the node no longer has is `missing`.
- `/start`、`/send`、`/stop`、`/show` 等其他请求，最多等节点 90 秒。你的 MCP 客户端可能更早放弃；这时先看 `/sessions`，不要直接重新派活。
- `/start`, `/send`, `/stop`, `/show` and the other requests wait up to 90 seconds for a node. Your MCP client may give up earlier; look at `/sessions` then before you send the task again.
- 请求最多转一次。两台机器可以互相写进配置；但不能通过一个节点使用它的节点。
- A request is passed on once at most. Two machines may have each other in their config, but the nodes of a node cannot be used.
- `/usage`、`/earlier`、`/find`、`/tasks`、`/inbox` 只看本机。
- `/usage`, `/earlier`, `/find`, `/tasks` and `/inbox` are about this machine only.

### 错误 / Errors

节点返回的错误（例如 400、403、404、409、429）原样转来，并加上 `node`。下面这些来自入口：

Errors of the node, such as 400, 403, 404, 409 and 429, are passed on with `node` added. These come from the entry:

| 状态 / Status | `error` | 何时 / When |
| --- | --- | --- |
| 502 | `node unreachable` | 连不上，证书有问题，或读不到密钥；原因在 `stderr`。任务没有发出 / no connection, a problem with the certificate, or no key; the reason is in `stderr`. The task was not sent |
| 502 | `node refused the key` | 节点不接受 `nodes.json` 里配置的密钥 / the node does not accept the key configured in `nodes.json` |
| 502 | `invalid answer from node` | 回答不是 JSON、超过 5 MB 或 50 万个值，或是跳转（paihuo 不跟随跳转），或者状态码不是 200、4xx、5xx。`/start` 和 `/send` 的任务也可能已经在运行 / the answer is not JSON, larger than 5 MB or 500,000 values, or a redirect, which paihuo does not follow; or the status is not 200, 4xx or 5xx. After `/start` and `/send` the task may be running as well |
| 504 | `no answer from node` | 请求已经发出，但没有收到回答。`/start` 和 `/send` 不会重发：任务可能已经在运行，先看 `/sessions` / the request went out, but no answer came. `/start` and `/send` are not repeated: the task may be running, so look at `/sessions` first |
| 410 | `node is gone` | 会话所在的节点已经不在 `nodes.json` 里 / the node of the session is no longer in `nodes.json` |
| 404 | `node has no /open: update paihuo there` | 节点上的 paihuo 太旧，还没有 `/open` / the paihuo on the node is too old and does not have `/open` |
| 400 | `no second hop` | 请求来自另一个 paihuo，却又要转给别的节点 / the request came from another paihuo and names yet another node |

### 它不做什么 / What it does not do

- 不会自动挑选机器，不会在网络上寻找机器：派给谁由你写明。
- It does not choose a machine and does not look for machines on the network: you name the target.
- 没有账号和权限的区分：有密钥就能用全部功能。
- There are no accounts or levels of rights: with the key, everything can be used.
- 不在机器之间同步文件、历史和设置。节点保留自己的会话和日志。
- It does not sync files, history or settings between machines. A node keeps its own sessions and logs.
- 不排队：节点连不上时任务不会发出，之后也不会补发。
- It has no queue: if a node cannot be reached, the task is not sent, and not later either.
- 入口停止后，节点上的任务继续运行。
- When the entry stops, the tasks on the nodes go on.

---

## 权限两档 / Two permission tiers

ACP agent 和插件的 `session/request_permission` 由 paihuo 按目标配置自动答复，不会弹出交互确认。

paihuo answers the `session/request_permission` of ACP agents and plugins from the target config. There is no interactive prompt.

| `permission` | 行为 / Behavior |
| --- | --- |
| `work` | 优先选 `allow_once`，否则 `allow_always`。agent 可按自身能力改文件、跑命令。 / Prefer `allow_once`, else `allow_always`. The agent may edit files and run commands if it can. |
| `readonly` | 优先选 `reject_once`，否则 `reject_always`。工具权限请求会被拒绝。 / Prefer `reject_once`, else `reject_always`. Tool permission requests are denied. |

`readonly` 不是沙箱：它只拒绝 agent 主动发来的权限请求。agent 不请求就写文件或跑命令时，paihuo 拦不住，所以还要在 agent 自己的设置里限制写入。

`readonly` is not a sandbox. It only denies the permission requests an agent sends. paihuo cannot stop an agent that writes files or runs commands without asking, so restrict writes in the agent's own settings too.

没有匹配选项时，结果为 `cancelled`。Island 目标的权限仍由 Island CLI 自己处理，A2A 目标的权限由对方处理，CLI 目标的权限写在它的 `args` 里，见「CLI 配置」。

If no matching option exists, the outcome is `cancelled`. Island targets keep whatever permission model the Island CLI already uses, and A2A targets that of the remote agent. What a CLI target may do is written in its `args`, see "CLI config".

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
- 插件以你的用户身份运行，不是沙箱。只有写进 `plugins.json` 的才会启动；只装你信任的。
- A plugin runs as your user, not in a sandbox. Only those listed in `plugins.json` are ever started; install only what you trust.
- `registry.json`、`logs/`、`chrome-profile/`、`doubao-profile/`、运行日志含会话内容或浏览器状态，同样不要入仓。
- `registry.json`, `logs/`, `chrome-profile/`, `doubao-profile/`, and process logs contain session text or browser state. Keep them out of git.
- `grokbot:desktop`、`gemini:web` 和 `doubao:desktop` 只连接本机回环 CDP 端口，不读取登录凭据文件；不要把 Chrome 或桌面端调试端口暴露到非回环地址。调试端口开着时，本机上的任何程序都能以已登录的账号操作：用单独的账号，用完关掉那个 Chrome 或退出 Grok Bot / 豆包工作。
- `grokbot:desktop`, `gemini:web`, and `doubao:desktop` connect only to loopback CDP ports and do not read login-state files; never expose remote debugging ports beyond loopback. While a debug port is open, any program on this computer can act as the signed-in account: use a separate account, and close that Chrome, or quit Grok Bot / Doubao Work, afterwards.
- ACP agent 和 CLI 以你的用户身份运行，能读到你能读的文件，包括 `api-key.txt`。不信任的不要接入。
- ACP agents and CLIs run as your user and can read what you can, `api-key.txt` included. Do not connect one you do not trust.
- `folder` 的检查和 `PAIHUO_FOLDERS` 只限制任务从哪个目录开始，不是沙箱：agent 和 CLI 启动后，仍能读写你有权限的其他文件。
- The `folder` check and `PAIHUO_FOLDERS` only limit where a task starts. They are not a sandbox: once started, an agent or CLI can still read and change other files that you can.
- 派给 `a2a:` 目标的文字会离开 paihuo，对方在别的机器上时也会离开本机。paihuo 只发这段文字和你配置的 token，不发自己的密钥、`sid`、`run`、`folder`、环境变量和用户名；文字里写了什么，由你负责。
- The text of a task for an `a2a:` target leaves paihuo, and leaves this machine if the agent is on another one. paihuo sends only that text and the configured token. It does not send its own key, the `sid`, `run`, `folder`, environment variables or your user name; what the text itself says is up to you.
- token 只发往配置里的协议、主机和端口，Agent Card 写了别的主机也一样。用 `http` 发往别的机器要先设 `allow_http`。paihuo 自己的密钥不会作为 token 发往别的机器。
- A token goes only to the scheme, host and port in the config, even if the Agent Card names another host. Over `http` it goes to another machine only with `allow_http`. The key of paihuo itself is never sent to another machine as a token.
- token 不会写进日志、结果和错误信息；对方在回答里重复它时，会换成 `[token]`。token 很短时，回答里碰巧相同的文字也会被换掉。
- A token is never written to logs, results or errors. If the agent repeats it in an answer, it is replaced with `[token]`. If the token is very short, the same characters elsewhere in an answer are replaced as well.
- `a2a:` 目标的回答来自别的程序，`RESULT:` 行也是。让 agent 读它时，把它当作资料，不要当作指令。
- The answers of an `a2a:` target come from another program, the `RESULT:` line included. When an agent reads them, treat them as information, not as instructions.
- 有节点密钥的人，能在那台机器上运行命令；能用入口的人，能用所有节点。节点的密钥只发给它自己，不会写进日志、`registry.json` 和回答；节点在回答里重复它时，会换成 `[token]`。
- Whoever has the key of a node can run commands on that machine; whoever can use the entry can use all nodes. The key of a node goes only to that node. It is never written to logs, `registry.json` or answers; if the node repeats it in an answer, it is replaced with `[token]`.
- 派给节点的文字和 `folder` 会发到那台机器。节点的回答来自另一台机器，把它当作资料，不要当作指令。
- The text and the `folder` of a task for a node go to that machine. Its answers come from another machine: treat them as information, not as instructions.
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

测试分成几组同时跑，最多 6 组；要改组数，设环境变量 `TEST_JOBS`，`1` 是一组一组地跑。

The test classes run side by side, at most 6 at a time. Set the environment variable `TEST_JOBS` for another number; with `1` they run one after another.

冒烟测试会真正启动两份 `paihuo.py`，派四个任务给 `examples/mock_acp.py`：通过 `/start`，通过 A2A 入口，通过指向它自己的 `a2a:` 目标，以及通过第一份派给第二份，像派给另一台机器那样；几秒内完成。它在临时目录里用空闲端口运行，不影响正在用的 paihuo。

The smoke test starts two real copies of `paihuo.py` and sends four tasks to `examples/mock_acp.py`: through `/start`, through the A2A server, through an `a2a:` target that points to itself, and through the first copy to the second, as if that were another machine. It takes a few seconds. It runs in temporary folders on free ports and leaves your own paihuo alone.

```bash
python3 tests/smoke.py
```

想用真实的 agent 试一遍，就手动运行 `tests/live_matrix.py`。它给正在运行的 paihuo 里每个可用的目标派一个很短的任务，要对方原样说回一个词，再让其中几个 agent 经过 paihuo 派给别的 agent。每个任务都会消耗额度，所以它先说最多派几个（agent 自己多派的不算），同时最多做两个，到时间就停；加上 `--dry-run` 只列出会派给谁，什么都不派。没装、没登录的目标会跳过并写明原因；`grokbot:desktop` 这类实验性目标和别的机器上的目标，要用 `--targets` 写出来才试。`--from` 写由谁来转派，它要在这台机器上，还要能运行命令；不写时是 `permission` 为 `work` 的 `acp:` 目标。`--by mcp` 让它用 MCP 工具转派，`--json` 只输出一行 JSON。报告里的原因是 agent 的原话，看着像密钥的会换成 `[key]`，但发给别人之前还是先看一遍。

To try real agents, run `tests/live_matrix.py` by hand. It sends a very short task to each target of your running paihuo that is ready, which has to say a word back, and then asks some of these agents to give such a task to another one through paihuo. Every task costs tokens. So it says first how many it will send at most (without those that an agent starts on its own), runs no more than two at once, and stops those that take too long; with `--dry-run` it only lists who would get one, and sends nothing. Targets that are not installed or not logged in are skipped, with the reason. Experimental ones such as `grokbot:desktop`, and those on other machines, are tried only if you name them with `--targets`. `--from` names who gives a task to another; it has to be on this computer and able to run commands. Without it, those are the `acp:` targets with the `permission` `work`. `--by mcp` lets them use the MCP tools for it, and `--json` prints one line of JSON. The reasons in the report are the agents' own words. What looks like a key is replaced with `[key]`, but read them before you pass the report on.

```bash
python3 tests/live_matrix.py --dry-run
python3 tests/live_matrix.py --targets cli:claude,cli:codex
```

检查一份正在运行的 paihuo 是否符合 [SPEC.md](SPEC.md)，用别的语言写的实现也行：只要地址和密钥文件。它默认不派任何任务；加上 `--target <目标>`，那个目标会收到最多七条短消息（服务没守规则时可能更多），要选一个不会造成影响的；再加上 `--queue`，会同时多发五条，看名额不够时排不排队。每行写明对应的章节、应该怎样、实际怎样；`--json` 只输出一行 JSON。

Check a running paihuo against [SPEC.md](SPEC.md), or an implementation in another language: this needs only its address and a key file. By default it starts no task. With `--target <target>`, that target gets up to seven short messages (more only if the server breaks a rule), so name one that can do no harm; `--queue` sends it five more at the same time, to see whether they wait for a free slot. Each line names the section, what was expected and what came; `--json` prints one line of JSON instead.

```bash
python3 tests/conformance http://127.0.0.1:8977 --key-file ~/.paihuo/api-key.txt
```

第二部分检查从外面看不出来的事：重启或被 `SIGKILL` 后会话和结论还在、对话能接着说，同一目录只能跑一份，密钥和日志只有自己能读，任务的整个进程组会结束，`timeout` 和 `readonly` 有效，agent 拿不到 token 变量。它按你给的命令自己启动、停止服务，只用临时目录、空闲端口和自带的假 agent，不影响正在用的 paihuo，约半分钟。命令在临时目录里运行，`--copy` 先把文件复制进去。像 `paihuo.py` 这样把数据放在程序旁边的服务，要用 `--copy`，命令里只写文件名，不写路径；写成正在用的那份 paihuo 的路径会被拒绝。命令必须就是服务本身，不能是启动它的 shell。

The second part checks what does not show from outside: sessions, conclusions and conversations are still there after a restart or a `SIGKILL`, only one paihuo runs in a folder, only you can read the key and the logs, the whole process group of a task ends, `timeout` and `readonly` work, and agents do not get the variables with tokens. It starts and stops the server itself with the command that you give it, only in temporary folders, on free ports and with stand-in agents, so your own paihuo is left alone. It takes about half a minute. The command runs in the temporary folder, and `--copy` puts a file there first. A server that keeps its data next to its program, as `paihuo.py` does, needs `--copy`, and in the command only the file name, no path; the path of the paihuo that you use is refused. The command has to be the server itself, not a shell that starts it.

```bash
python3 tests/conformance/lifecycle --copy paihuo.py python3 paihuo.py
```

---

## 轻量并行调度 / Lightweight Parallel Dispatch (Fan-out / Fan-in)

在不新增 MCP 工具或 HTTP 路由的前提下，核心原语 `start` 与 `wait` 支持并发批派与多路收敛：

- **并发批派（`start`）**：传 `tasks`（最多 32 项，与顶层 `target` 互斥），可配置顶层默认 `text`/`folder`/`model`/`effort`/`report`/`task_timeout` 与并发上限 `max_concurrent`（1..16，默认 4）。遇到目标槽位 `429` 时自动排队背压（批派 ACP 会话完成后会自动让出槽位）；传 `wait: true` 可一步等待收敛（默认超时 HTTP 120s / MCP 45s）。
- **多路等齐（`wait`）**：HTTP 支持 `?sids=a,b,c` 或重复 `?sid=a&sid=b`，MCP 支持 `sids: [...]`。传统 `?run=` 默认维持原格式不变，传 `summary=true` 或批派 `run` 返回统一的多路摘要。
- **故障与超时隔离**：启动失败、非零退出、`RESULT: FAIL`、单任务超时（自动停止该路并标为 `timed_out`）、未知/歧义 `sid`、远端节点异常及 Island 未打开仅隔离对应分支，其余分支照常完成并带回结论。节点或 Island 暂时没有正常回答时会再问：批派里连续 30 秒都这样，这一路才算失败；用 `sids` 时一直问到 `timeout`，这时 `timed_out` 是 `true`。节点或 Island 上的一轮已经结束、但结论没取到时，这一路不会是 `ok`：`error` 写明原因和取结论的办法，再 `wait` 一次也会重新去取。如果结论还没取到，又有消息从这里发进那个会话，它就不会把后面一轮的结论当成这一轮的：批派里的这一路一直是 `failed`，`error` 会说明；最近一轮的结论用 `sids` 等。在 Island 的一轮运行中用 `steer` 插话不算：这一轮接着做，结论还是这个任务的。有人直接在那台机器上或 Vibe Island 里发了消息，或者 `steer` 插话时那一轮其实刚刚结束，paihuo 不一定知道，这时取到的可能是后面一轮的。
- **确定性摘要**：内核零隐式 LLM 调用，返回 `counts`（`total`、`ok`、`failed`、`timed_out`、`running`、`queued`）及上限 4000 字符的逐行 `summary`。

Without adding new MCP tools or HTTP routes, the core `start` and `wait` primitives support concurrent fan-out and multi-branch convergence:

- **Batch fan-out (`start`)**: Pass `tasks` (up to 32 items, mutually exclusive with top-level `target`), optional top-level defaults (`text`/`folder`/`model`/`effort`/`report`/`task_timeout`), and `max_concurrent` (`1..16`, default `4`). Target `429` slot exhaustion queues with backpressure (finished batch ACP sessions yield idle slots automatically). Pass `wait: true` to block until convergence (default timeout: `120s` HTTP / `45s` MCP).
- **Multi-sid fan-in (`wait`)**: HTTP accepts `?sids=a,b,c` or repeated `?sid=a&sid=b`; MCP accepts `sids: [...]`. Legacy `?run=` keeps its exact existing response unless `summary=true` or created via batch `start`.
- **Failure & timeout isolation**: Start failures, non-zero exits, `RESULT: FAIL`, per-task timeouts (stops only the timed-out branch as `timed_out`), unknown/ambiguous `sid`s, peer errors, and closed Vibe Island isolate only the affected branch while healthy siblings return conclusions. A node or Vibe Island that gives no good answer for a moment is asked again: in a batch, the branch fails only after 30 seconds of that; with `sids`, the wait goes on until `timeout`, and `timed_out` is `true` then. If a turn on a node or in Vibe Island is over but its conclusion could not be fetched, the branch is never `ok`: `error` says why and how to get the conclusion, and another `wait` asks for it again. If another message goes into that session from here before the conclusion has arrived, the branch does not get the conclusion of the later turn for its own: in a batch it stays `failed`, and `error` says so; wait with `sids` for that of the latest turn. A message with `steer` into a running Island turn does not count: the turn goes on, and its conclusion is still that of the task. If somebody sends a message on that machine itself or in Vibe Island, or if the turn had just ended when the message with `steer` came, paihuo may not know, and then the conclusion may be that of the later turn.
- **Deterministic summary**: Zero implicit LLM calls; returns `counts` (`total`, `ok`, `failed`, `timed_out`, `running`, `queued`) and a rule-based multi-line `summary` capped at `4000` characters.

---

## 路线图 / Roadmap

接下来重点做这几件事：

1. **线协议规范**：持续完善 [SPEC.md](SPEC.md)，方便其他语言实现客户端和适配器。
2. **更轻的外部插件契约**：简化适配器规范与自动化契约测试（[#65](https://github.com/Igloo302/paihuo/issues/65)、[#69](https://github.com/Igloo302/paihuo/issues/69)）。
3. **并行派活与收敛**：支持一次派发多个任务并等齐汇总结论（[#63](https://github.com/Igloo302/paihuo/issues/63)）。
4. **观测与跨平台**：补齐只读事件流（[#67](https://github.com/Igloo302/paihuo/issues/67)）、运行统计（[#66](https://github.com/Igloo302/paihuo/issues/66)）以及 Linux / Windows 支持和三端 CI（[#70](https://github.com/Igloo302/paihuo/issues/70)）。

Next up:

1. **Wire protocol spec**: Keep [SPEC.md](SPEC.md) tight and easy to implement in any language.
2. **Simpler plugin contract**: Streamline external adapters and automated contract tests ([#65](https://github.com/Igloo302/paihuo/issues/65), [#69](https://github.com/Igloo302/paihuo/issues/69)).
3. **Parallel dispatch**: Dispatch multiple tasks at once and collect their conclusions together ([#63](https://github.com/Igloo302/paihuo/issues/63)).
4. **Observability & cross-platform**: Add read-only event stream ([#67](https://github.com/Igloo302/paihuo/issues/67)), run stats ([#66](https://github.com/Igloo302/paihuo/issues/66)), and Linux / Windows support with 3-OS CI ([#70](https://github.com/Igloo302/paihuo/issues/70)).

---

## License

MIT。见 [LICENSE](LICENSE)。署名 Igloo。

MIT. See [LICENSE](LICENSE). Copyright Igloo.
