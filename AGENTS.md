# AGENTS.md — paihuo 安装与检查指南

`paihuo` 是纯命令行、无头（Headless）、Agent 友好的本机多 Agent 派活路由器与极简协议层（默认只回结论行，不内置 UI，内核不隐式消耗大模型 Token）。本指南面向在本机安装、升级或检查 `paihuo` 的 AI Agent：所有步骤非交互、只连回环地址 `127.0.0.1`。

## 1. 先检查是否已安装

```bash
paihuo status --json || ~/.local/bin/paihuo status --json
```

若返回 `ok: true` 且 `state: "running"`，直接使用返回的 `http_url`、`mcp_url`、`key_path` 和 `target_ids`，无需重装。

## 2. 非交互安装或升级

```bash
# 从 GitHub 安装或升级（默认 ~/.paihuo，端口 8977；不覆盖已有密钥和配置，保留用户加进服务文件的变量）
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash -s -- --json

# 本地已克隆仓库
bash install.sh --json

# 可选参数：自定义端口 / 跳过开机自启 / 不改 shell 配置
bash install.sh --json --port 8978 --no-service --no-path-edit
```

从旧版本升级：`grokbot:desktop`、`gemini:web` 和 `doubao:desktop` 现在是插件，不再随 paihuo 安装，安装输出的 JSON 里不会提到。默认安装后这三项在 `scan --json` 里显示 `not_installed` 属正常现象；仅当用户明确要使用其中某一个，或派活时遇到已迁为插件的提示时，再告诉他要装一次插件：https://github.com/Igloo302/paihuo/tree/main/experimental

也可用环境变量 `PAIHUO_JSON=1` 启用单行 JSON 输出（`install.sh` 与全部 `paihuo` 子命令，包括 `check-plugin` 和 `serve`，均支持 `--json` / `PAIHUO_JSON=1`）。系统服务注册失败时会自动回退到后台进程，并在 `service_fallback` 字段说明原因。

退出码约定：`0` 成功，`1` 运行或检查失败（如服务未运行、端口冲突、缺少密钥、插件自查失败），`2` 命令行参数无效，`130` 用户中断；派活的命令另有 `3`、`4`，见 3.2。

## 3. 关键 JSON 字段

- 通用：`ok`（布尔）、`command`、`exit_code`（整数退出码）、`code`（失败时的稳定错误码）、`message`、`hints`（建议数组）
- 成功字段：`http_url`、`mcp_url`、`key_path`、`bin_path`、`in_path`、`target_ids`（可直接传给 `/start` 的目标 ID）、`targets_by_tier`（`status` / `doctor` 返回）、`service_mode`、`service_fallback`、`service_note`（不为 `null` 时转告用户：服务文件里有内容被换掉了，可能是用户改过的，原文件存在哪里；`uninstall` 返回的是留下了哪些文件）
- `island`：`ok`、`missing`（没装，不影响其他目标）、`not_running`（装了没打开：请用户打开 Vibe Island，其他目标照常能用）、`error`（真的出错）。`target_ids` 为空而 `targets` 里有数量时，是 `/targets` 还没回答，稍后再查，不要重装
- `server`、`server_note`：只有用户选了试用中的新版服务，或者换服务没有做完时才有。`server` 是现在用的服务（`ts`、`python`，说不准时为 `null`）；`server_note` 不为 `null` 时，把它原样转告用户。用哪个服务由用户决定，不要自己执行 `paihuo server ts` 或 `paihuo server python`
- 当 `in_path` 为 `false` 时，直接调用 `bin_path`（通常为 `~/.local/bin/paihuo`），不要依赖当前 shell 的 `PATH`。

## 3.1 零摩擦自检与 MCP 配置

```bash
# 扫描全机目标可用状态（ready / needs_login / not_installed / not_running / needs_config / disabled / error）与修复提示
<bin_path> scan --json
<bin_path> scan --tier standard --status needs_login --json

# 全面环境与服务健康体检（含全机目标扫描结果 scanned_targets 与 scan_summary）
<bin_path> doctor --json

# 生成常见宿主（claude-code / cursor / generic / all）的 MCP 配置片段
# 一定要加 --json：不加会直接显示密钥，加了是 <PAIHUO_API_KEY> 占位符。用户同意、由本机脚本直接写进配置文件时，才加 --include-token
<bin_path> mcp-config --client claude-code --json
```

## 3.2 从命令行派活

```bash
<bin_path> targets --json
<bin_path> run cli:codex --folder ~/code/app --timeout 100 --json - < task.md
<bin_path> wait <run> --timeout 100 --json
<bin_path> events --once --json
```

- 结论在 `sessions[].result`。`run` 可以一次写几个目标，`sessions` 里各有一项。
- `paihuo events` 连接本机 `GET /events`（SPEC 2.6 的 `event: status` 快照）。`--json` 时标准输出为 JSONL（每行一个 JSON 对象，字段含 `seq`、`reason`、`paused`、`running`、`attention`、`failed`、`ts`），适合管道；`--once` 对应 `?once=1`，只收初始 snapshot 后退出。
- 退出码：`0` 都做完了，`1` 有任务失败或对方在等回答（看 `code`：`task_failed`、`needs_input`、`refused`），`2` 命令写错了，`3` 服务没运行或连不上（`events` 亦然），`4` 还没有结论：任务还没做完（`still_running`），或已经结束但结论没取到（`no_conclusion`）。这时用返回的 `run` 再执行 `wait`，不要重新派。接连几次仍是 `no_conclusion`，把 `sessions` 里的 `error` 转告用户。若 `error` 含 `another message has gone into the session`，停止对同一 `run` 反复 `wait`，照返回的 `hints` 去等最近一轮。
- 完整流程（接着说、停下、出错怎么办）见 `skills/paihuo/SKILL.md`。

## 4. 常见错误码与处理

| 错误码 (`code`) | 处理方式 |
| --- | --- |
| `port_in_use_by_other_paihuo` | 询问用户是复用现有服务，还是改用返回字段中的 `suggested_port`（`--port`） |
| `port_in_use` | 改用 `suggested_port` 或停止占用进程后重试 |
| `python_missing` / `python_too_old` | 需要 Python 3.9+，把 `hints` 原样转告用户 |
| `download_failed` / `extract_failed` | 检查网络或改用本地源码 `--from <path>` |
| `service_conflict` | 同名 launchd/systemd 服务已指向其他目录，询问用户或指定 `--label` |
| `service_file_unreadable` | launchd/systemd 服务文件（`service_path`）无法解析，paihuo 没有动它：把 `detail` 和 `hints` 转告用户，不要自己删除，里面可能有用户加的变量 |
| `service_file_unwritable` | 服务文件（`service_path`）或它所在的目录不能写，paihuo 没有动它：把 `detail` 和 `hints` 转告用户，不要自己改权限 |
| 其他运行异常 | 执行 `<bin_path> doctor --json` 与 `<bin_path> logs --json` 获取结构化诊断 |

## 5. 红线

- **不要读取、打印或粘贴明文密钥**（`api-key.txt`、`paihuo key --raw` 或不带 `--json` 的 `paihuo mcp-config`）。`paihuo key --json` 仅返回脱敏值与 `key_path`；`key --raw --json` 会被拒绝。
- **仅连接回环地址** `127.0.0.1`（或用户明确提供的 Tailnet HTTPS 地址），不要把服务绑定到 `0.0.0.0`。
- 若仓库内存在正在运行的服务，切勿擅自执行 `uninstall --purge` 或删除数据目录。
