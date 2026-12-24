# AGENTS.md — paihuo 安装与检查指南

`paihuo` 是纯命令行、无头（Headless）、Agent 友好的本机多 Agent 派活路由器与极简协议层（默认只回结论行，不内置 UI，内核不隐式消耗大模型 Token）。本指南面向在本机安装、升级或检查 `paihuo` 的 AI Agent：所有步骤非交互、只连回环地址 `127.0.0.1`。

## 1. 先检查是否已安装

```bash
paihuo status --json || ~/.local/bin/paihuo status --json
```

若返回 `ok: true` 且 `state: "running"`，直接使用返回的 `http_url`、`mcp_url`、`key_path` 和 `target_ids`，无需重装。

## 2. 非交互安装或升级

```bash
# 从 GitHub 安装或升级（默认 ~/.paihuo，端口 8977；不覆盖已有密钥和配置）
curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash -s -- --json

# 本地已克隆仓库
bash install.sh --json

# 可选参数：自定义端口 / 跳过开机自启 / 不改 shell 配置
bash install.sh --json --port 8978 --no-service --no-path-edit
```

也可用环境变量 `PAIHUO_JSON=1` 启用单行 JSON 输出（`install.sh` 与 `paihuo` 子命令均支持 `--json` / `PAIHUO_JSON=1`）。系统服务注册失败时会自动回退到后台进程，并在 `service_fallback` 字段说明原因。

## 3. 关键 JSON 字段

- 通用：`ok`（布尔）、`command`、`code`（失败时的稳定错误码）、`message`、`hints`（建议数组）
- 成功字段：`http_url`、`mcp_url`、`key_path`、`bin_path`、`in_path`、`target_ids`（可直接传给 `/start` 的目标 ID）、`service_mode`、`service_fallback`
- `island`：`ok`、`missing`（没装，不影响其他目标）、`not_running`（装了没打开：请用户打开 Vibe Island，其他目标照常能用）、`error`（真的出错）。`target_ids` 为空而 `targets` 里有数量时，是 `/targets` 还没回答，稍后再查，不要重装
- 当 `in_path` 为 `false` 时，直接调用 `bin_path`（通常为 `~/.local/bin/paihuo`），不要依赖当前 shell 的 `PATH`。

## 4. 常见错误码与处理

| 错误码 (`code`) | 处理方式 |
| --- | --- |
| `port_in_use_by_other_paihuo` | 询问用户是复用现有服务，还是改用返回字段中的 `suggested_port`（`--port`） |
| `port_in_use` | 改用 `suggested_port` 或停止占用进程后重试 |
| `python_missing` / `python_too_old` | 需要 Python 3.9+，把 `hints` 原样转告用户 |
| `download_failed` / `extract_failed` | 检查网络或改用本地源码 `--from <path>` |
| `service_conflict` | 同名 launchd/systemd 服务已指向其他目录，询问用户或指定 `--label` |
| 其他运行异常 | 执行 `<bin_path> doctor --json` 与 `<bin_path> logs --json` 获取结构化诊断 |

## 5. 红线

- **不要读取、打印或粘贴明文密钥**（`api-key.txt` 或 `paihuo key --raw`）。`paihuo key --json` 仅返回脱敏值与 `key_path`；`key --raw --json` 会被拒绝。
- **仅连接回环地址** `127.0.0.1`（或用户明确提供的 Tailnet HTTPS 地址），不要把服务绑定到 `0.0.0.0`。
- 若仓库内存在正在运行的服务，切勿擅自执行 `uninstall --purge` 或删除数据目录。
