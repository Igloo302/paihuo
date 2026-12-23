# paihuo

本机 HTTP 桥：把 Vibe Island CLI、ACP agent 和 headless CLI 收成一套带 Bearer 密钥的 API。

A local HTTP bridge that exposes the Vibe Island CLI, ACP agents, and headless CLIs behind one Bearer-authenticated API.

---

## 是什么 / What it is

**中文。** paihuo 在本机 `127.0.0.1:8977` 提供 HTTP API。Island 目标走 `~/.vibe-island/bin/island`；`acp:` 目标走本机 ACP 进程（stdio JSON-RPC）；`cli:` 目标把 prompt 填进 argv 后单次拉起本机 CLI。首次启动会在仓库目录生成 `api-key.txt`。除 `GET /health` 外，请求都要带 `Authorization: Bearer <key>`。

**English.** paihuo listens on `127.0.0.1:8977`. Island targets go through `~/.vibe-island/bin/island`. Targets named `acp:<name>` spawn a local ACP process over stdio JSON-RPC. Targets named `cli:<name>` run a local CLI once, with the prompt inserted into argv. The first start writes `api-key.txt` in the repo directory. Every route except `GET /health` requires `Authorization: Bearer <key>`.

依赖 / Requirements: macOS 或同类 Unix、Python 3 标准库、可选的 Vibe Island CLI、可选的 Node/`npx`（Claude / Codex ACP）、可选的 headless CLI（`claude`、`codex`、`grok`）。

---

## 架构 / Architecture

```
Client
  |  Authorization: Bearer <api-key>
  v
paihuo  (127.0.0.1:8977)
  |-- Island CLI     ~/.vibe-island/bin/island --json ...
  |-- ACP agents     acp-targets.json  ->  stdio JSON-RPC
  |                    examples/mock_acp.py | claude-agent-acp | codex-acp
  |-- headless CLI   cli-targets.json  ->  argv, no shell, 600s
  |                    claude -p | codex exec | grok -p
  +-- local state    api-key.txt
                     registry.json
                     logs/<sid>.md
                     logs/<sid>.stderr.log
```

`/start` 可带 `run`，之后用 `/wait?run=` 等这一批会话。ACP 会话空闲 15 分钟后回收，最多同时 4 路。CLI 目标是单次进程，全文写入 `logs/<sid>.md`，registry 只保留结论行。

`/start` may include `run`; `/wait?run=` then waits for that batch. Idle ACP sessions expire after 15 minutes. At most 4 ACP sessions run at once. A CLI target is a one-shot process: full stdout goes to `logs/<sid>.md`, and the registry keeps only the conclusion line.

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

Island 会话需要已安装 Vibe Island CLI。只用 ACP 或 CLI 时，分别配好 `acp-targets.json`、`cli-targets.json`；`/sessions` 仍会调用 Island CLI。

Island sessions need the Vibe Island CLI. ACP-only or CLI-only use still needs the matching targets file; `/sessions` still calls the Island CLI.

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

Tailnet 内的调用仍要带 Bearer 密钥。

Callers on the tailnet still need the Bearer key.

---

## API

除 `/health` 外均需 Bearer。JSON 请求体。默认超时 60 秒。

All routes except `/health` need the Bearer key. POST bodies are JSON. Default timeout is 60 seconds.

| 方法 | 路径 | 说明 / Notes |
| --- | --- | --- |
| GET | `/health` | 无鉴权，返回 `ok` / no auth, returns `ok` |
| GET | `/sessions` | 会话列表，含 ACP 与 CLI / session list, including ACP and CLI |
| GET | `/pending` | `attention` 非空的会话 / sessions with non-empty `attention` |
| GET | `/usage` | Island `usage` |
| GET | `/earlier?limit=` | 默认 20，最大 50 / default 20, max 50 |
| GET | `/find?q=&timeout=` | 搜索，`q` 必填 / search, `q` required |
| GET | `/wait?sid=` 或 `run=` `&timeout=` | 等到 `waiting_for_input` / `done` / `failed`；默认 120s，最大 600s |
| GET | `/targets` | Island 目标 + `acp:<name>` + `cli:<name>` |
| GET | `/show?sid=&limit=&offset=&extract=result` | 会话内容；`extract=result` 取最后一行 `RESULT:` |
| GET | `/tasks?pending=` | Island `tasks` |
| GET | `/inbox?limit=` | Island `inbox` |
| POST | `/start` | `target`, `text`；可选 `folder` `model` `effort` `run` `report`。`acp:<name>` 走 ACP，`cli:<name>` 走 headless CLI |
| POST | `/send` | `sid`, `text`；Island 可选 `steer`。CLI 会话返回 400 |
| POST | `/archive` | `sid` |
| POST | `/stop` | `sid`；ACP / CLI 会结束进程组 |
| POST | `/resume` `/restart` | `sid`；ACP / CLI 会话返回 400 |

`report: true` 时会在任务末尾追加：做完最后一行输出 `RESULT: <一句话结论>`，失败输出 `RESULT: FAIL <原因>`。

When `report` is true, the task text gets a suffix asking the agent to end with `RESULT: <one-line conclusion>` or `RESULT: FAIL <reason>`.

---

## ACP 配置 / ACP config

复制示例后按本机改：

Copy the example and edit it for this machine:

```bash
cp acp-targets.example.json acp-targets.json
```

每项字段：`name`、`cmd`、`args`（字符串数组）、`permission`（`work` 或 `readonly`）。相对路径相对于 `paihuo.py` 所在目录解析。`/start` 的 `target` 写成 `acp:mock`、`acp:claude-acp`、`acp:codex-acp`。

Each entry has `name`, `cmd`, `args` (string array), and `permission` (`work` or `readonly`). Relative paths resolve against the directory that contains `paihuo.py`. Start ACP with `target` set to `acp:mock`, `acp:claude-acp`, or `acp:codex-acp`.

`examples/mock_acp.py` 是无第三方依赖的 ACP v1 假 agent，用来自测权限往返和 `RESULT:` 行。

`examples/mock_acp.py` is a stdlib ACP v1 stub for permission round-trips and the `RESULT:` line.

---

## CLI 配置 / CLI config

复制示例后按本机改：

Copy the example and edit it for this machine:

```bash
cp cli-targets.example.json cli-targets.json
```

每项字段：`name`、`cmd`、`args`（字符串数组，用 `{prompt}` 占位）、`extract`（`last-line` 或 `json-field:<path>`）。`/start` 的 `target` 写成 `cli:claude`、`cli:codex`、`cli:grok`。进程以 argv 启动，不经过 shell；超时 600 秒后对进程组 SIGTERM/SIGKILL。stdout 全文写入 `logs/<sid>.md`，stderr 写入 `logs/<sid>.stderr.log`，registry 只存提取出的结论行。CLI 会话不能 `/send`。

Each entry has `name`, `cmd`, `args` (string array with a `{prompt}` placeholder), and `extract` (`last-line` or `json-field:<path>`). Start with `target` set to `cli:claude`, `cli:codex`, or `cli:grok`. The process is spawned with argv and no shell; after 600 seconds the process group is killed. Full stdout goes to `logs/<sid>.md`, stderr to `logs/<sid>.stderr.log`, and the registry stores only the extracted conclusion. CLI sessions cannot `/send`.

示例里的三条命令来自本机 `--help`：`claude -p` / `--print`、`codex exec`、`grok -p` / `--single`。

The three example commands match local `--help`: `claude -p` / `--print`, `codex exec`, and `grok -p` / `--single`.

---

## 权限两档 / Two permission tiers

ACP 的 `session/request_permission` 由 paihuo 按目标配置自动答复，不会弹出交互确认。

paihuo answers ACP `session/request_permission` from the target config. There is no interactive prompt.

| `permission` | 行为 / Behavior |
| --- | --- |
| `work` | 优先选 `allow_once`，否则 `allow_always`。agent 可按自身能力改文件、跑命令。 / Prefer `allow_once`, else `allow_always`. The agent may edit files and run commands if it can. |
| `readonly` | 优先选 `reject_once`，否则 `reject_always`。工具权限请求会被拒绝。 / Prefer `reject_once`, else `reject_always`. Tool permission requests are denied. |

没有匹配选项时，结果为 `cancelled`。Island 目标的权限仍由 Island CLI 自己处理。

If no matching option exists, the outcome is `cancelled`. Island targets keep whatever permission model the Island CLI already uses.

---

## 安全边界 / Security boundary

- 只监听 `127.0.0.1`。不要改成对外地址，不要做端口映射到公网。
- Listen on `127.0.0.1` only. Do not bind a public address or publish the port to the internet.
- 密钥在 `api-key.txt`（权限 `0600`）。请求头使用 `Authorization: Bearer <key>`。不要把密钥提交进 git、写进 plist 或发到聊天。
- The key lives in `api-key.txt` (mode `0600`). Send `Authorization: Bearer <key>`. Do not commit the key, put it in a plist, or paste it into chat.
- `registry.json`、`logs/`、运行日志含会话内容，同样不要入仓。
- `registry.json`, `logs/`, and process logs contain session text. Keep them out of git.
- Tailscale Serve 只适合作为 Tailnet 内的可选入口。禁止 Funnel，禁止把服务暴露到公网。
- Tailscale Serve is an optional tailnet-only front. Do not use Funnel, and do not expose the service publicly.
- `work` 档 ACP 目标能在本机执行写操作。只给信任的 agent 开 `work`。
- A `work` ACP target can make local writes. Grant `work` only to agents you trust.
- CLI 目标会按配置执行本机命令。只把信任的 CLI 写进 `cli-targets.json`。
- A CLI target runs the configured local command. Put only trusted CLIs in `cli-targets.json`.

---

## License

MIT。见 [LICENSE](LICENSE)。署名 Igloo。

MIT. See [LICENSE](LICENSE). Copyright Igloo.
