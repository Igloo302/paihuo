# paihuo

纯命令行、无头（Headless）、Agent 友好的本机多 Agent 派活路由器与极简协议层。通过统一入口（本机 HTTP API 与原生 MCP Streamable HTTP）把任务派发给异构 Agent，查状态、等结果，默认只回结论行（`RESULT:`），保持主会话上下文干净。开源底座严格保持确定性路由与规则提取，不内置 UI，也不在内核里隐式消耗大模型 Token。

> 本文档为中文精简入口，完整双语参考（含全部配置细节、A2A / 插件 / 多机与安全边界）请见 [README.md](README.md)。  
> 线协议规范：[SPEC.md](SPEC.md) · Agent 自助安装：[AGENTS.md](AGENTS.md) · AI 索引：[llms.txt](llms.txt) · 贡献指南：[CONTRIBUTING.md](CONTRIBUTING.md)

---

## 是什么

`paihuo` 监听本机 `127.0.0.1:8977`（默认端口），用最小协议原语（核心 4 个 MCP 工具 `targets` / `start` / `wait` / `show`，完整端点共暴露 17 个与 HTTP 一一对应的工具）解决异构 Agent 的统一派活问题：

- **解决什么痛点**：把不同 CLI、ACP 进程、A2A 服务、标准桥接和可选的实验性桌面/网页桥接收敛到一套 Bearer 鉴权接口。
- **为什么只回结论行**：运行过程与全文写入 `logs/<sid>.md`，`registry.json` 与默认返回面聚焦 `RESULT:` 结论行，避免长日志挤占主力 Agent 上下文、减少主会话 Token 消耗。
- **最小接入方式**：一键安装后调用 `paihuo status --json`，或直接连接 `http://127.0.0.1:8977/mcp`（Bearer 密钥位于 `api-key.txt`）。除 `GET /health` 和 A2A Agent Card 外，所有请求均需 `Authorization: Bearer <key>`。
- **轻量并行调度**：不新增 MCP 工具或 HTTP 路由；`start` 支持 `tasks[]` 并发批派（内置 `max_concurrent` 并发上限、429 排队背压、可选单任务超时与 `wait: true`），`wait` 支持 `sids` 多路等齐（故障/超时自动隔离，并返回 `counts` 与 4000 字符上限的确定性 `summary`；传统 `wait?run=` 默认保持原格式，传 `summary=true` 启用摘要）。

依赖：macOS 或同类 Unix、Python 3.9+（仅用标准库）；可选 Vibe Island CLI、Node/`npx`（Claude / Codex ACP）、headless CLI（`claude`、`codex`、`grok`、`opencode`）。

### 最小接入

```bash
# 安装并启动（默认 ~/.paihuo，端口 8977）
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash

# Agent 自检（单行 JSON，不输出明文密钥）
paihuo status --json || ~/.local/bin/paihuo status --json

# 列出可用目标（MCP Streamable HTTP）
KEY=$(cat ~/.paihuo/api-key.txt)
curl -sS -X POST http://127.0.0.1:8977/mcp \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"targets","arguments":{}}}'
```

---

## 非目标（Non-Goals）

- **不做内置 GUI / Web 看板**：开源底座永久保持纯 CLI 与机器可读接口，不引入前端构建与界面维护负担。
- **不做重型编程 IDE / 工作区管理器**：不涉足 Git Worktree 管理、终端分屏、代码 Diff 审阅等重型开发工作流。
- **不做纯聊天聚合器，不做云端托管执行**：只做本机与跨机 Agent 能力的轻量调度管道，内核不隐式调用大模型。

---

## 目标适配器分层

| 层级 | 目标 | 协议与机制 | 说明 |
| --- | --- | --- | --- |
| 核心 / 标准协议层 | `cli:<name>` | 每轮 argv 启动（无 shell） | `cli-targets.json`；默认超时 600s，最多 4 路并发，部分目标支持 `resume` 续话（如 `claude`、`codex`） |
| 核心 / 标准协议层 | `acp:<name>` | stdio JSON-RPC (ACP v1) | `acp-targets.json`；多轮会话，最多 4 路并发，空闲 15 分钟结束；agent 支持时，之后还能接着 `/send` |
| 核心 / 标准协议层 | `a2a:<name>` | HTTP(S) JSON-RPC (A2A 1.0 / 0.3) | `a2a-targets.json`；同时支持作为 A2A 服务端（`/a2a/<target>/`）暴露 ACP/CLI 目标 |
| 核心 / 标准协议层 | `<plugin>:<target>` | stdio JSON-RPC (ACP v1 子集) | `plugins.json` + `plugins/<name>/`；免改内核接入新目标，见 [docs/plugins.md](docs/plugins.md) |
| 核心 / 标准协议层 | `<node>/<target>` | HTTP(S) 单跳转发 | `nodes.json`；跨机调用其他 paihuo 实例，禁止二跳防环 |
| 核心 / 标准协议层 | Island 目标 | `~/.vibe-island/bin/island --json` | Vibe Island 标准桥接；未安装或未打开时不影响其他目标 |
| 实验性目标 | `grokbot:desktop` | 本机回环 CDP (`9333`) | 依赖 Grok Bot 桌面端界面与调试端口，最多 1 路并发 |
| 实验性目标 | `gemini:web` | 本机 Chrome CDP (`9222`) | 依赖网页版界面与登录态，最多 1 路并发（含 `gemini_web_images.py`） |
| 实验性目标 | `doubao:desktop` | 本机回环 CDP (`9334`) | 依赖豆包工作/桌面端界面与调试端口，单轮一问一答，不保证长期维护 |

---

## CLI 常用命令

| 命令 | 说明 |
| --- | --- |
| `paihuo setup` | 安装/初始化目录、配置、命令入口与本机服务 |
| `paihuo status` | 查看运行状态与已就绪目标 |
| `paihuo doctor` | 逐项检查环境、配置、权限和服务健康 |
| `paihuo start` / `stop` / `restart` | 启动、停止或重启服务 |
| `paihuo serve` | 前台运行服务（支持 `--dir`、`--port`） |
| `paihuo logs` | 查看最近日志（`-n/--lines` 指定行数，`--stdout` 看标准输出） |
| `paihuo key` | 查看脱敏密钥与调用示例（`--raw` 输出完整密钥） |
| `paihuo init --refresh` | 追加新安装的命令行工具到 `cli-targets.json` |
| `paihuo check-plugin` | 自查插件清单与一轮协议交互 |
| `paihuo uninstall` | 卸载服务和命令入口（加 `--purge` 一并删除数据目录） |

---

## 路线图

开源底座演进保持克制，聚焦以下 4 个方向：

1. **协议标准化**：持续完善与语言无关的线协议规范（[SPEC.md](SPEC.md)）与极简的 Agent 自助接入体验。
2. **插件化适配器契约**：固化极薄的单文件 Adapter 规范，降低开发者与 Coding Agent 贡献新目标的成本。
3. **轻量并行调度**：在现有原语上增强并发派发（fan-out）与等齐收敛（wait-all）。
4. **无状态多机串联**：在现有 `nodes.json` 单跳转发基础上演进极简 `peers` 机制（如 `node:target` / `node/job_id` 风格寻址、防环与短超时降级），通过单个 MCP 入口调度多台设备，而非重型分布式框架。

---

## License

MIT。见 [LICENSE](LICENSE)。署名 Igloo。
