# paihuo

[English](README.md) | **简体中文**

把你电脑上的多个 AI Agent 收成一个本地派活入口。主力 Agent 通过 `paihuo`（HTTP / MCP）把任务派给 Codex、Claude Code、Grok、OpenCode 等目标，等它跑完，只拿回一行结论（`RESULT:`）——完整日志留在本地 `logs/` 里，不占满主对话上下文。

> 本文档为中文快速入门。完整参考（全部配置项、A2A、插件、多机与安全细节）见 [README.md](README.md)。  
> 相关文档：[SPEC.md](SPEC.md) · [AGENTS.md](AGENTS.md) · [llms.txt](llms.txt) · [CONTRIBUTING.md](CONTRIBUTING.md)

---

## 30 秒上手

需要 Python 3.9+（仅用标准库）。macOS / Linux 完整支持**标准**目标（CLI、ACP、A2A、非 CDP 插件、节点）。**原生 Windows** 可运行同一套 Python 服务，核心单元测试与 `tests/smoke.py` 在 CI 的 `windows-latest` 上验证；请使用 CLI / ACP 标准目标。实验性 CDP 桌面/网页插件（`grokbot:desktop`、`gemini:web`、`doubao:desktop`）**不支持**原生 Windows。Vibe Island 仍仅 macOS。

```bash
# 1. 一键安装并启动（默认 ~/.paihuo，监听 127.0.0.1:8977）
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash

# 2. 看看这台机器上哪些 Agent 已经能直接用
paihuo scan

# 3. 生成 MCP 配置，贴进 Claude Code / Cursor 即可
paihuo mcp-config --client claude-code

# 4. 或者直接在终端里派一个活，等它做完，只打印结论
paihuo run cli:codex "跑一遍测试，告诉我哪些失败"
```

装好后，主力 Agent 只需四个动作就能派完一个活：

1. `targets` — 看有哪些目标（例如 `cli:codex`、`acp:claude-acp`、`tokyo/cli:codex`）
2. `start` — 把任务和工作目录派出去，立刻拿到 `sid`
3. `wait` — 等这一轮结束
4. `show(extract="result")` — 只取最后一行 `RESULT:` 结论；想查过程时再看完整日志

也可以直接用 `curl` 调：

```bash
KEY=$(cat ~/.paihuo/api-key.txt)
curl -sS -X POST http://127.0.0.1:8977/mcp \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"targets","arguments":{}}}'
```

---

## 它适合什么场景

- **让主力 Agent 委托子任务**：把跑测试、读代码、查问题派给另一个 CLI 或 ACP Agent，只把一句话结论带回主会话。
- **跨工具统一调用**：不管底层是 CLI、ACP 进程、A2A 服务还是另一台机器上的 `paihuo`，调用方式完全一致。
- **多台机器协同**：在 `nodes.json` 里配好家里或服务器上的 `paihuo`，一个入口就能派活到 `tokyo/cli:codex`。
- **低成本排错**：每轮完整 stdout/stderr 都落盘在 `logs/<sid>.md` 和 `logs/<sid>.stderr.log`，随时可查。

`paihuo` 只做本地命令行与 HTTP/MCP 调度，本身只有 Python 标准库代码，保持小而稳定。

---

## 已支持的 Agent

运行 `paihuo scan` 可以看到本机哪些目标已经就绪。下面这些 Agent 都在示例配置里带好了可用条目；安装对应 CLI 并登录（或配好 API key）后即可派活。

| Agent | 目标 ID | 方式 | 说明 |
| --- | --- | --- | --- |
| Claude Code | `cli:claude` | CLI（`claude -p`） | 默认只读，支持续聊 |
| Claude Code | `acp:claude-acp` | ACP（`@agentclientprotocol/claude-agent-acp`） | 多轮 ACP 会话 |
| Codex | `cli:codex` | CLI（`codex exec --json`） | 默认只读，支持续聊 |
| Codex | `acp:codex-acp` | ACP（`@agentclientprotocol/codex-acp`） | 多轮 ACP 会话 |
| CodeBuddy Code | `cli:codebuddy` | CLI（`codebuddy -p`） | 默认只读，支持续聊 |
| DeepSeek Harness | `cli:dsh` | CLI（`dsh headless --json`） | 只读，使用 API key，支持续聊 |
| Grok CLI | `cli:grok` | CLI（`grok -p`） | 单轮 |
| OpenCode | `cli:opencode` | CLI（`opencode run`） | 自带免费模型，无需登录 |
| OpenCode 1.19.6 | `acp:<自定义名>` | ACP（`opencode acp`） | 已实测会话续聊；需自行在 `acp-targets.json` 添加条目 |

**通过可选桥接与开放协议**

- **Vibe Island**（`island` 桥接）：可选，暴露本机 Island 已接入的 Agent（如 `auto-claude`、`auto-codex`、`antigravity-launch`、Hermes）。不是必需的，见完整文档「不用 Vibe Island」。
- **A2A Agent**：任何 A2A 1.0 / 0.3 服务都可写进 `a2a-targets.json`（示例含 `a2a:hermes`）；已用官方 `a2a-sdk` 1.4.1 服务与 `paihuo` 自身的 A2A 入口验证。
- **ACP 下的 Hermes / Antigravity**：`acp:hermes`（`hermes acp`）与 `acp:antigravity`（`agy acp`，需 1.6.1+）已按文档写出，但尚未实测，见「不用 Vibe Island」。
- **自定义 CLI、插件与其它机器**：任何单次运行并把结果打印到 stdout 的 CLI、`plugins/<name>/` 下的插件、`nodes.json` 里的其它 `paihuo` 实例，分别以 `cli:`、`<plugin>:`、`<node>/<target>` 派活。

**实验性 CDP 桥接**（可选，仅本机回环调试端口，并发 1）

| Agent | 目标 ID | 说明 |
| --- | --- | --- |
| Grok Bot 桌面端 | `grokbot:desktop` | 支持续聊；必要时带调试端口启动应用 |
| Gemini 网页版 | `gemini:web` | `gemini.google.com`，支持续聊与下载生成的图片 |
| 豆包工作 / 桌面端 | `doubao:desktop` | 单轮一问一答，不保证长期维护 |

`acp:mock` 是仅用标准库写的 ACP 自测桩，不是真实 Agent。

---

## 平台支持

| 层级 | macOS | Linux | 原生 Windows |
| --- | --- | --- | --- |
| **Tier 1 — 标准**（`cli:`、`acp:`、`a2a:`、非 CDP 插件、`nodes.json`） | 支持 | 支持 | 支持（Python 服务；后台进程安装） |
| **Tier 2 — Island 桥接** | 支持（Vibe Island 应用） | 不可用 | 不可用 |
| **Tier 3 — 实验性 CDP**（`grokbot:desktop`、`gemini:web`、`doubao:desktop`） | 装插件 | 装插件 | **不支持** |
| **跨机实时 peer**（如 macOS Hub → Linux/Windows `paihuo`） | — | — | **[#70](https://github.com/Igloo302/paihuo/issues/70) 第一切片范围外**，需第二台实体机联调 |

CI 在 `ubuntu-*`、`macos-latest`、`windows-latest` 上运行 `python -m unittest discover -t . -s tests` 与 `tests/smoke.py`（Windows 作业设置 `PYTHONUTF8=1`）。

原生 Windows 上 ACP 标准错误走管道，不能像 Unix 那样通过 `pass_fds` 继承带锁的日志 fd，因而「孤儿进程占锁」检测弱于 macOS/Linux；结束进程树使用 `taskkill /F /T`。

## 支持的目标

标准目标走稳定协议或本地 CLI；实验性目标依赖第三方的桌面端、网页界面或服务，都是插件，用哪个装哪个。

| 层级 | 目标 | 方式 | 说明 |
| --- | --- | --- | --- |
| 标准 | `cli:<name>` | 每轮 argv 启动（无 shell） | `cli-targets.json`；默认超时 600s，最多 4 路并发，部分目标支持 `resume` 续话（如 `claude`、`codex`） |
| 标准 | `acp:<name>` | stdio JSON-RPC (ACP v1) | `acp-targets.json`；多轮会话，最多 4 路并发，空闲 15 分钟结束，支持时可继续 `/send` |
| 标准 | `a2a:<name>` | HTTP(S) JSON-RPC (A2A 1.0 / 0.3) | `a2a-targets.json`；也支持通过 `/a2a/<target>/` 对外暴露 ACP/CLI 目标 |
| 标准 | `<plugin>:<target>` | stdio JSON-RPC (ACP v1 子集) | `plugins.json` + `plugins/<name>/`；写插件即可接入新目标，见 [docs/plugins.md](docs/plugins.md) |
| 标准 | `<node>/<target>` | HTTP(S) 单跳转发 | `nodes.json`；调用其他机器上的 `paihuo` |
| 标准 | Island 目标 | `~/.vibe-island/bin/island --json` | 可选的 Vibe Island 桥接 |
| 实验性插件 | `grokbot:desktop`、`gemini:web`、`doubao:desktop`、`muse:gadget` | 本机回环 CDP（`9333`、`9222`、`9334`）；`muse` 是配对后直连 Muse 的服务 | 操作 Grok Bot、豆包工作的桌面端和 Gemini 网页版，或把任务交给 Muse；不随 paihuo 安装，要用的照 [experimental/](experimental/README.md) 装一次 |

示例配置里的 CLI 有 `cli:claude`、`cli:codex`、`cli:codebuddy`、`cli:dsh`、`cli:grok` 和 `cli:opencode`。其中 `cli:codebuddy`（腾讯 CodeBuddy Code，npm 包 `@tencent-ai/codebuddy-code`）只读，已在 2.191.3 实测（支持续聊与只读限制），见 [README.md](README.md) 的「CodeBuddy Code」。

`/targets` 每条记录都带 `"tier": "standard"` 或 `"tier": "experimental"`。可以用 `PAIHUO_EXPERIMENTAL` 开关实验性插件（默认开启；设为 `0`/`off` 全部关闭，或填子集如 `gemini,grokbot`）。

对外只有一个网址的服务，例如飞书 Aily、Dify、Coze、n8n、Make，或公司自己写的机器人，用插件 [`examples/webhook`](examples/webhook/README.md) 派活给它们，目标写成 `webhook:<名字>`。

要让任务出现在 Antigravity 应用里，用 [`examples/antigravity`](examples/antigravity/README.md)：把它复制到应用的插件文件夹，在 `a2a-targets.json` 里加一项，目标就是 `a2a:antigravity`。paihuo 能看状态、拿答案、接着说、停止；权限问题在应用里回答。只用替身测过，还没有在真的应用上试过。

---

## 常用命令

| 命令 | 说明 |
| --- | --- |
| `paihuo setup` | 初始化目录、配置、命令入口与本机服务 |
| `paihuo status` | 查看运行状态与已就绪目标 |
| `paihuo doctor` | 检查环境、配置、权限和服务健康 |
| `paihuo scan` | 扫描本机可用目标、登录状态与修复提示（支持 `--tier` / `--status`） |
| `paihuo targets` / `sessions` | 列出能派给谁、所有的活 |
| `paihuo run` | 派活，等它做完，只打印结论；可以一次写几个目标 |
| `paihuo wait` / `show` / `send` / `cancel` | 接着等、看全文、接着说、停下一个活 |
| `paihuo mcp-config` | 生成 `claude-code` / `cursor` / `generic` 的 MCP 配置片段（`--mask` 脱敏） |
| `paihuo start` / `stop` / `restart` | 启动、停止或重启服务 |
| `paihuo serve` | 前台运行服务（支持 `--dir`、`--port`） |
| `paihuo server` | 看用的是哪个服务，或换成试用中的新版（见 [README.md](README.md)「试用新版服务」） |
| `paihuo logs` | 查看最近日志（`-n/--lines` 指定行数，`--stdout` 看标准输出） |
| `paihuo key` | 查看脱敏密钥与调用示例（`--raw` 输出完整密钥） |
| `paihuo init --refresh` | 把新装的 CLI 工具追加到 `cli-targets.json` |
| `paihuo check-plugin` | 自查插件清单与一轮协议交互 |
| `paihuo uninstall` | 卸载服务和命令入口（加 `--purge` 一并删除数据目录） |

所有子命令均支持 `--json`（或 `PAIHUO_JSON=1`），方便脚本和 AI Agent 调用。派活的命令怎么用、退出码是什么意思，见 `paihuo run --help`。

---

## 下一步计划

1. 完善线协议规范（[SPEC.md](SPEC.md)），方便其他语言客户端和适配器对接。
2. 简化外部插件契约与自动化契约测试（[#65](https://github.com/Igloo302/paihuo/issues/65)、[#69](https://github.com/Igloo302/paihuo/issues/69)）。
3. 增强轻量并行调度：并发派发与多路结果收敛（[#63](https://github.com/Igloo302/paihuo/issues/63)）。
4. 补齐只读事件流（[#67](https://github.com/Igloo302/paihuo/issues/67)）、运行统计（[#66](https://github.com/Igloo302/paihuo/issues/66)）以及 Linux / Windows 支持与三端 CI（[#70](https://github.com/Igloo302/paihuo/issues/70)）。

---

## License

MIT。见 [LICENSE](LICENSE)。署名 Igloo。
