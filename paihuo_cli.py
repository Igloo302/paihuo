#!/usr/bin/env python3
"""User-friendly CLI and service manager for paihuo (Python 3.9+ stdlib only)."""

from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import functools
import http.client
import importlib
import json
import os
import platform
import plistlib
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple, Union

DEFAULT_PORT = 8977
DEFAULT_MAC_LABEL = "com.igloo.paihuo"
DEFAULT_LINUX_SERVICE = "paihuo"
LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PATH_BLOCK_START = "# >>> paihuo >>>"
PATH_BLOCK_END = "# <<< paihuo <<<"
HEALTH_TIMEOUT_SEC = 15.0
HEALTH_REPLY_SEC = 12.0  # /health may wait 2 s for ps, 5 s for Vibe Island and 2 s for ps again.
STOP_TIMEOUT_SEC = 6.0
MANAGER_SEC = 10  # For one answer of launchctl or systemctl.
LAUNCHD_STILL_ENDING = 36  # EINPROGRESS: bootout did not wait for the end of the service.
BREAKS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # Ctrl-C, `kill` and a terminal that is closed.

CONFIG_FILES = (
    "acp-targets.json",
    "cli-targets.json",
    "a2a-targets.json",
    "nodes.json",
    "plugins.json",
)

# The two servers. service.json says which one an installation uses; if it does not, it is the Python version.
PYTHON_SERVER = "python"
NEW_SERVER = "ts"
APP_FOLDER = "app"  # Of the new one, next to paihuo.py. Nothing of the Python version is in it.
APP_PROGRAM = "paihuo"  # Its Node. With this name, `killall node` does not end paihuo.
APP_CODE = "paihuo.mjs"
APP_VERSION = re.compile(r"paihuo (\S+) \(Node (\S+), (\S+)\)")
APP_VERSION_SEC = 60  # macOS looks at the whole program before its first start.
SICK_SERVER_SEC = 10  # So long the new server may take to end after it has not started, then it is killed.
# What Node writes below an error that nobody has caught, and the error itself.
NODE_TRACE = ("    at ", "Node.js v")
NODE_ERROR = re.compile(r"\w*Error\b")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CANCELLED = 130
USAGE_ERROR_CODES = frozenset(("invalid_args", "invalid_port", "invalid_label"))
# They work with the running service, and are in paihuo_tasks.py.
TASK_COMMANDS = ("targets", "run", "wait", "show", "send", "sessions", "cancel")
# The commands that read their own arguments, and the module of each.
PARTS = {**dict.fromkeys(TASK_COMMANDS, "paihuo_tasks"), "server": "paihuo_switch"}

# The entries for the CLIs and ACP targets that init/scan look for.
CLI_EXAMPLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cli-targets.example.json")
ACP_EXAMPLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acp-targets.example.json")

TARGET_STATUS_LABELS = {
    "ready": "可用",
    "needs_login": "缺登录",
    "not_installed": "未安装",
    "not_running": "未启动",
    "needs_config": "未配置",
    "disabled": "已禁用",
    "error": "异常",
}
CLI_INSTALL_HINTS = {
    "claude": "安装 Claude Code CLI（如 npm i -g @anthropic-ai/claude-code），完成后运行 paihuo init --refresh。",
    "codex": "安装 Codex CLI（如 npm i -g @openai/codex），完成后运行 paihuo init --refresh。",
    "codebuddy": "安装 CodeBuddy Code（如 npm i -g @tencent-ai/codebuddy-code；叫 codebuddy 或 codebuddy-code 的 npm 包是别的程序），完成后运行 paihuo init --refresh。",
    "grok": "安装 Grok CLI，完成后运行 paihuo init --refresh。",
    "opencode": "安装 OpenCode CLI，完成后运行 paihuo init --refresh。",
}
EXPERIMENTAL_ENV_DISABLED = ("0", "false", "no", "off", "none")
EXPERIMENTAL_ENV_ENABLED = ("1", "true", "yes", "on", "all")
EXPERIMENTAL_KINDS = ("grokbot", "gemini", "doubao")
DEFAULT_DOUBAO_APPS = (
    "/Applications/DoubaoWork.app",
    "~/Applications/DoubaoWork.app",
    "/Applications/Doubao.app",
    "~/Applications/Doubao.app",
)

WRAPPER_MARKER = "# paihuo-cli-wrapper"

# In the service file paihuo decides what is started, where, and the variables PATH, PAIHUO_PORT
# and (launchd only) HOME. Everything else in it belongs to the user and is kept: launchd and
# systemd know dozens of settings, and a variable or a limit that disappears changes what paihuo
# does without a word.
LAUNCHD_OWN_KEYS = ("Label", "ProgramArguments", "WorkingDirectory", "StandardOutPath", "StandardErrorPath")
LAUNCHD_DROPPED_KEYS = ("Program", "Disabled")  # They would start another program, or none.
LAUNCHD_OWN_VARIABLES = ("HOME", "PATH", "PAIHUO_PORT")
SYSTEMD_OWN_KEYS = (("Service", "ExecStart"), ("Service", "WorkingDirectory"), ("Service", "Environment"))
SYSTEMD_OWN_VARIABLES = ("PATH", "PAIHUO_PORT")
# A run of blanks, or a word of an Environment= line, which may be quoted as a whole or in part.
UNIT_WORD_RE = re.compile(r"""[ \t]+|(?:[^\s"'\\]|\\.|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')+""")

HELP_TEXT = """paihuo — 本机 AI 任务桥命令行工具

常用命令：
  paihuo status              查看服务运行状态与已就绪目标
  paihuo doctor              逐项检查环境、配置、权限、服务健康与全机目标状态
  paihuo scan                一键扫描全机可用目标（可用 / 缺登录 / 未安装）与修复提示
  paihuo mcp-config          输出 Claude Code / Cursor / 通用 MCP 配置片段
  paihuo start               启动后台服务
  paihuo stop                停止后台服务
  paihuo restart             重启后台服务
  paihuo logs [-n 50]        查看最近日志（加 --stdout 看标准输出）
  paihuo key                 查看调用地址与脱敏密钥（加 --raw 输出完整密钥）
  paihuo init [--refresh]    初始化缺失配置；--refresh 追加新检测到的命令行工具
  paihuo setup               执行完整初始化、注册服务并验证健康
  paihuo uninstall           卸载服务和命令行入口（默认保留数据；加 --purge 一并删除）
  paihuo check-plugin ...    转发给 paihuo.py --check-plugin 检查插件
  paihuo serve               在前台运行 paihuo（调试用）
  paihuo server              看用的是哪个服务：Python 版，或者试用中的新版
  paihuo server ts <压缩包>  换成新版试用；换回来：paihuo server python

派活：
  paihuo targets                    能派给谁
  paihuo run <目标> "任务内容"      派活，等它做完，只打印结论；可以一次写几个目标
  paihuo wait <sid>                 接着等
  paihuo show <sid>                 看全文
  paihuo send <sid> "接着说的话"    接着说，等下一个结论
  paihuo sessions                   看所有的活
  paihuo cancel <sid>               停下一个活（paihuo stop 停的是服务）
  选项和退出码见 paihuo run --help

常见选项：
  --dir PATH                 指定安装/数据目录（也可用 PAIHUO_HOME）
  --port PORT                指定监听端口（默认 8977，也可用 PAIHUO_PORT）
  --label NAME               指定 launchd/systemd 服务名（也可用 PAIHUO_SERVICE_LABEL）
  --no-service               不注册开机自启，改为普通后台进程启动
  --json                     输出单行 JSON 结果（适合 AI Agent / 脚本；也可用 PAIHUO_JSON=1）
  --help                     显示本帮助

退出码：
  0    成功
  1    运行或检查失败（如服务未运行、端口冲突、缺少密钥、插件自查失败）
  2    命令行参数无效（如无效端口/选项/参数组合）
  3、4  只用于派活的命令，见 paihuo run --help
  130  操作被用户中断（Ctrl-C）
"""

JSON_MODE = False
HTTP_BODY_MAX = 1_048_576
LOG_TAIL_MAX_BYTES = 262_144


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


class CliError(Exception):
    """Expected user-facing error rendered in plain Chinese or structured JSON."""

    def __init__(
        self,
        message: str,
        hints: Optional[Sequence[str]] = None,
        detail: str = "",
        code: str = "error",
        extra: Optional[Dict[str, object]] = None,
        exit_code: Optional[int] = None,
    ):
        super().__init__(message)
        self.message = message
        self.hints = list(hints) if hints else []
        self.detail = detail
        self.code = code
        self.extra = dict(extra) if extra else {}
        if exit_code is None:
            self.exit_code = EXIT_USAGE if code in USAGE_ERROR_CODES else EXIT_ERROR
        else:
            self.exit_code = exit_code


def emit_json(payload: Dict[str, object]) -> None:
    out = dict(payload)
    if "exit_code" not in out:
        out["exit_code"] = EXIT_OK if out.get("ok") else EXIT_ERROR
    # Readers of JSON expect UTF-8. Where the locale has another encoding, ASCII is that too.
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    escaped = encoding.lower() not in ("utf-8", "utf8")
    sys.stdout.write(json.dumps(out, ensure_ascii=escaped, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def say(text: str = "") -> None:
    if JSON_MODE:
        return
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def err_say(text: str) -> None:
    if JSON_MODE:
        return
    try:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
    except BrokenPipeError:
        # Nobody reads it any more. That must not cost the work or what goes to stdout.
        nobody = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nobody, sys.stderr.fileno())
        os.close(nobody)


def format_cli_error(exc: CliError) -> str:
    lines = ["[失败] " + exc.message]
    if exc.detail:
        lines.append("详情：" + exc.detail)
    if exc.hints:
        lines.append("建议：")
        for hint in exc.hints:
            lines.append("  - " + hint)
    return "\n".join(lines)


def validate_port(raw: object) -> int:
    text = str(raw).strip() if raw is not None else ""
    if not text or not text.isascii() or not text.isdigit():
        raise CliError(
            "端口号无效：%r（必须是 1 到 65535 之间的整数）。" % (raw,),
            hints=["请改用例如 --port 8977 或 --port 8978。"],
            code="invalid_port",
        )
    port = int(text)
    if not 1 <= port <= 65535:
        raise CliError(
            "端口号超出范围：%d（必须是 1 到 65535 之间的整数）。" % port,
            hints=["请改用例如 --port 8977 或 --port 8978。"],
            code="invalid_port",
        )
    return port


def validate_label(raw: str) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if not text or text.startswith("-") or not LABEL_RE.match(text) or ".." in text:
        raise CliError(
            "服务名无效：%r。" % (raw,),
            hints=["只能包含字母、数字、点、短横线或下划线（1 到 64 个字符，不能以短横线开头），例如 com.igloo.paihuo。"],
            code="invalid_label",
        )
    return text


def default_label(platform_name: Optional[str] = None) -> str:
    env_label = os.environ.get("PAIHUO_SERVICE_LABEL", "").strip()
    if env_label:
        return validate_label(env_label)
    plat = platform_name or platform.system()
    if plat == "Darwin":
        return DEFAULT_MAC_LABEL
    return DEFAULT_LINUX_SERVICE


def default_home() -> str:
    return os.path.expanduser("~")


def default_bin_dir(home: Optional[str] = None) -> str:
    env_bin = os.environ.get("PAIHUO_BIN_DIR", "").strip()
    if env_bin:
        return os.path.abspath(os.path.expanduser(env_bin))
    return os.path.join(home or default_home(), ".local", "bin")


def default_install_dir(home: Optional[str] = None) -> str:
    env_home = os.environ.get("PAIHUO_HOME", "").strip()
    if env_home:
        return os.path.abspath(os.path.expanduser(env_home))
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.isfile(os.path.join(here, "paihuo.py")):
        return here
    return os.path.join(home or default_home(), ".paihuo")


def resolve_dir(raw: Optional[str], home: Optional[str] = None) -> str:
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return default_install_dir(home=home)


def default_python_bin() -> str:
    exe = sys.executable
    if exe:
        return exe
    return shutil.which("python3") or "python3"


def build_service_path(current_path: Optional[str] = None, home: Optional[str] = None) -> str:
    base_home = home or default_home()
    raw_path = os.environ.get("PATH", "") if current_path is None else current_path
    candidates: List[str] = []
    for entry in raw_path.split(os.pathsep):
        if entry and os.path.isabs(entry):
            candidates.append(entry)
    candidates.extend(
        [
            "/opt/homebrew/bin",
            "/opt/homebrew/sbin",
            "/usr/local/bin",
            os.path.join(base_home, ".local", "bin"),
            os.path.join(base_home, ".vibe-island", "bin"),
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
    )
    seen = set()
    ordered: List[str] = []
    for entry in candidates:
        norm = os.path.normpath(entry)
        if norm in seen or not os.path.isdir(norm):
            continue
        seen.add(norm)
        ordered.append(norm)
    return os.pathsep.join(ordered)


def detect_local_tools(search_path: Optional[str] = None, home: Optional[str] = None) -> Dict[str, object]:
    base_home = home or default_home()
    path_value = build_service_path(current_path=search_path, home=base_home)
    examples_error = ""
    try:
        examples = validate_json_list_file(CLI_EXAMPLE_PATH)
    except CliError as exc:
        # It is only needed to add entries. The rest must go on working.
        err_say("[!] 示例配置不可用，不会添加新的 CLI 目标：%s" % exc.message)
        examples_error = exc.message
        examples = []
    clis: List[Dict[str, object]] = []
    for item in examples:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("name", "cmd")):
            continue
        found = shutil.which(item["cmd"], path=path_value)
        if found:
            clis.append(dict(item, path=found))
    npx_path = shutil.which("npx", path=path_value)
    island_path = os.path.join(base_home, ".vibe-island", "bin", "island")
    island_found = island_path if os.path.exists(island_path) else None
    return {
        "clis": clis,
        "examples_error": examples_error,
        "npx": npx_path,
        "island": island_found,
        "search_path": path_value,
    }


def _nonempty_file(path: str, min_bytes: int = 2) -> bool:
    try:
        return os.path.isfile(path) and os.path.getsize(path) > min_bytes
    except OSError:
        return False


def _nonempty_dir(path: str) -> bool:
    try:
        return os.path.isdir(path) and bool(os.listdir(path))
    except OSError:
        return False


def _json_file_has_any_key(path: str, keys: Sequence[str]) -> bool:
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as fh:
            raw = fh.read(262_144)
        data = json.loads(raw.decode("utf-8", "replace"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and any(bool(data.get(k)) for k in keys)


def _check_cli_auth(name: str, home: str) -> Tuple[bool, str, str]:
    """Read-only auth check without printing or storing any credential value.

    Returns (not known to be missing, detail, fix).
    """
    if name == "claude":
        env_keys = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
        if (
            any(os.environ.get(k) for k in env_keys)
            or _nonempty_file(os.path.join(home, ".claude", ".credentials.json"))
            or _json_file_has_any_key(os.path.join(home, ".claude.json"), ("oauthAccount", "primaryApiKey"))
        ):
            return True, "", ""
        return False, "未检测到登录态或 ANTHROPIC_API_KEY", "运行 claude 登录（或设置 ANTHROPIC_API_KEY），然后重试。"
    if name == "codex":
        if (
            os.environ.get("OPENAI_API_KEY")
            or os.environ.get("CODEX_API_KEY")
            or _nonempty_file(os.path.join(home, ".codex", "auth.json"))
            or _nonempty_file(os.path.join(home, ".config", "codex", "auth.json"))
        ):
            return True, "", ""
        return False, "未检测到登录态或 OPENAI_API_KEY", "运行 codex login 登录（或设置 OPENAI_API_KEY），然后重试。"
    if name == "codebuddy":
        # The manual names the keychain, but public projects that looked at the real
        # program (2.181 to 2.191) found this file, and next to it a mark after signing
        # out. CODEBUDDY_CONFIG_DIR does not move it.
        data = "Library/Application Support" if sys.platform == "darwin" else ".local/share"
        sign_in = os.path.join(
            home, data, "CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info"
        )
        if (
            os.environ.get("CODEBUDDY_API_KEY")
            or os.environ.get("CODEBUDDY_AUTH_TOKEN")
            or (_nonempty_file(sign_in) and not os.path.exists(sign_in + ".logged-out"))
        ):
            return True, "", ""
        folder = os.path.expanduser(os.environ.get("CODEBUDDY_CONFIG_DIR") or os.path.join(home, ".codebuddy"))
        if (
            _json_file_has_any_key(os.path.join(folder, "settings.json"), ("apiKeyHelper", "env"))
            or _nonempty_file(os.path.join(folder, "models.json"))
        ):
            return True, "未检测到登录态；%s 里可能有自己的 key，没有检查" % folder, ""
        return (
            False,
            "未检测到登录态或 CODEBUDDY_API_KEY",
            "在终端运行一次 codebuddy 并登录（或设置 CODEBUDDY_API_KEY），然后重试。",
        )
    if name == "grok":
        if (
            os.environ.get("XAI_API_KEY")
            or os.environ.get("GROK_API_KEY")
            or _nonempty_file(os.path.join(home, ".grok", "user-settings.json"))
            or _nonempty_file(os.path.join(home, ".config", "grok", "config.json"))
        ):
            return True, "", ""
        return False, "未检测到登录态或 XAI_API_KEY", "设置 XAI_API_KEY 环境变量（或运行 grok 登录）后重试。"
    if name == "opencode":
        env_keys = (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "OPENROUTER_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "DEEPSEEK_API_KEY",
            "XAI_API_KEY",
            "GROQ_API_KEY",
        )
        if (
            any(os.environ.get(k) for k in env_keys)
            or _nonempty_file(os.path.join(home, ".local", "share", "opencode", "auth.json"))
            or _nonempty_file(os.path.join(home, ".config", "opencode", "opencode.json"))
            or _nonempty_file(os.path.join(home, ".opencode.json"))
        ):
            return True, "", ""
        return False, "未检测到登录态或模型 API Key", "运行 opencode auth login（或设置模型提供商 API Key）后重试。"
    return True, "", ""


def _experimental_env_enabled(kind: str) -> bool:
    raw = os.environ.get("PAIHUO_EXPERIMENTAL")
    if raw is None or not raw.strip():
        return True
    normalized = raw.strip().lower()
    if normalized in EXPERIMENTAL_ENV_ENABLED:
        return True
    if normalized in EXPERIMENTAL_ENV_DISABLED:
        return False
    tokens = [tok.strip().lower() for tok in raw.split(",") if tok.strip()]
    if not tokens:
        return True
    return kind in tokens


def _resolve_cmd_path(cmd: str, install_dir: str, search_path: str) -> Optional[str]:
    raw = cmd.strip()
    if not raw:
        return None
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return expanded if os.path.isfile(expanded) else None
    looks_like_path = (
        raw.startswith((".", "~"))
        or os.sep in raw
        or (os.altsep is not None and os.altsep in raw)
        or raw.endswith((".py", ".js", ".mjs", ".cjs", ".sh"))
    )
    if looks_like_path and not raw.startswith("@"):
        candidate = os.path.abspath(os.path.join(install_dir, expanded))
        return candidate if os.path.isfile(candidate) else None
    return shutil.which(raw, path=search_path)


def _token_source_present(entry: Dict[str, object], install_dir: str) -> Tuple[bool, str]:
    token_env = entry.get("token_env")
    if isinstance(token_env, str) and token_env.strip():
        env_name = token_env.strip()
        if os.environ.get(env_name):
            return True, ""
        return False, "环境变量 %s 未设置" % env_name
    token_file = entry.get("token_file")
    if isinstance(token_file, str) and token_file.strip():
        raw = os.path.expanduser(token_file.strip())
        path = raw if os.path.isabs(raw) else os.path.abspath(os.path.join(install_dir, raw))
        try:
            if os.path.isfile(path):
                with open(path, "rb") as fh:
                    if fh.read(4096).strip():
                        return True, ""
        except OSError:
            pass
        return False, "凭据文件不存在或为空：%s" % path
    return True, ""


def _is_vibe_island_app_running() -> Optional[bool]:
    if sys.platform != "darwin":
        return None
    try:
        done = subprocess.run(
            ["/bin/ps", "-axo", "comm="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not done.stdout:
        return None
    pattern = re.compile(r"/Vibe Island\.app/Contents/MacOS/(?!island *$)[^/\n]+$", re.M)
    return bool(pattern.search(done.stdout))


def _safe_cdp_port(env_name: str, default: int) -> Optional[int]:
    raw = os.environ.get(env_name)
    if raw is None or not raw.strip():
        return default
    text = raw.strip()
    if text.isascii() and text.isdigit() and 1 <= int(text) <= 65535:
        return int(text)
    return None


def _load_optional_json_list(path: str) -> Tuple[List[object], str]:
    if not os.path.exists(path):
        return [], ""
    try:
        return validate_json_list_file(path), ""
    except CliError as exc:
        return [], exc.message


def _build_scan_summary(items: Sequence[Dict[str, object]]) -> Dict[str, object]:
    counts: Dict[str, int] = {status: 0 for status in TARGET_STATUS_LABELS}
    by_tier: Dict[str, Dict[str, int]] = {
        "standard": {"ready": 0, "total": 0},
        "experimental": {"ready": 0, "total": 0},
    }
    for item in items:
        status = str(item.get("status") or "error")
        if status in counts:
            counts[status] += 1
        tier = str(item.get("tier") or "standard")
        if tier not in by_tier:
            by_tier[tier] = {"ready": 0, "total": 0}
        by_tier[tier]["total"] += 1
        if status == "ready":
            by_tier[tier]["ready"] += 1
    return {"total": len(items), **counts, "by_tier": by_tier}


def scan_all_targets(
    install_dir: str,
    port: int,
    probe: Optional[Dict[str, object]] = None,
    tools: Optional[Dict[str, object]] = None,
    search_path: Optional[str] = None,
    home: Optional[str] = None,
) -> Dict[str, object]:
    """Scan local standard and experimental targets without reading or exposing secrets."""
    del port
    base_home = home or default_home()
    tool_info = tools if tools is not None else detect_local_tools(search_path=search_path, home=base_home)
    path_value = build_service_path(current_path=search_path, home=base_home)
    if search_path is None and isinstance(tool_info.get("search_path"), str):
        path_value = str(tool_info["search_path"])
    npx_path = tool_info.get("npx") if isinstance(tool_info.get("npx"), str) else None
    island_path = tool_info.get("island") if isinstance(tool_info.get("island"), str) else None
    examples_error = str(tool_info.get("examples_error") or "")

    live_health: Dict[str, object] = {}
    live_targets_resp: Dict[str, object] = {}
    live_exp_errors: Dict[str, str] = {}
    if isinstance(probe, dict) and probe.get("owned"):
        if isinstance(probe.get("health"), dict):
            live_health = probe["health"]  # type: ignore[assignment]
        if isinstance(probe.get("targets"), dict):
            live_targets_resp = probe["targets"]  # type: ignore[assignment]
        if isinstance(probe.get("experimental_errors"), dict):
            live_exp_errors = probe["experimental_errors"]  # type: ignore[assignment]

    items: List[Dict[str, object]] = []

    def add_target(
        target_id: str,
        tier: str,
        kind: str,
        status: str,
        configured: bool,
        detail: str = "",
        fix: str = "",
    ) -> None:
        items.append(
            {
                "id": target_id,
                "tier": tier,
                "kind": kind,
                "status": status,
                "status_label": TARGET_STATUS_LABELS.get(status, status),
                "configured": configured,
                "detail": detail,
                "fix": fix,
            }
        )

    # 1. CLI targets (standard)
    cli_cfg_raw, cli_cfg_err = _load_optional_json_list(os.path.join(install_dir, "cli-targets.json"))
    if cli_cfg_err:
        add_target("config:cli-targets.json", "standard", "config", "error", True, cli_cfg_err, "修正 cli-targets.json 的 JSON 格式后重试。")
    cli_cfg_by_name: Dict[str, Dict[str, object]] = {}
    for entry in cli_cfg_raw:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
            cli_cfg_by_name[entry["name"].strip()] = entry
    cli_example_by_name: Dict[str, Dict[str, object]] = {}
    if not examples_error:
        cli_ex_raw, _ = _load_optional_json_list(CLI_EXAMPLE_PATH)
        for entry in cli_ex_raw:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                cli_example_by_name[entry["name"].strip()] = entry
    cli_names_ordered: List[str] = list(cli_cfg_by_name.keys())
    for name in cli_example_by_name:
        if name not in cli_cfg_by_name:
            cli_names_ordered.append(name)
    for name in cli_names_ordered:
        configured = name in cli_cfg_by_name
        entry = cli_cfg_by_name.get(name) or cli_example_by_name[name]
        cmd = entry.get("cmd")
        if not isinstance(cmd, str) or not cmd.strip():
            add_target("cli:" + name, "standard", "cli", "error", configured, "配置缺少 cmd 字段", "检查 cli-targets.json 中该条目的 cmd 字段。")
            continue
        bin_path = _resolve_cmd_path(cmd, install_dir, path_value)
        if not bin_path:
            hint = CLI_INSTALL_HINTS.get(
                name,
                "安装命令 %s 并确保其在 PATH 中，完成后运行 paihuo init --refresh。" % cmd.strip(),
            )
            add_target("cli:" + name, "standard", "cli", "not_installed", configured, "未找到命令 %s" % cmd.strip(), hint)
            continue
        authed, auth_detail, auth_fix = _check_cli_auth(name, base_home)
        found = "%s（%s）" % (bin_path, auth_detail) if auth_detail else bin_path
        if not authed:
            fix = auth_fix if configured else auth_fix + " 随后运行 paihuo init --refresh。"
            add_target("cli:" + name, "standard", "cli", "needs_login", configured, found, fix)
            continue
        if not configured:
            add_target(
                "cli:" + name,
                "standard",
                "cli",
                "needs_config",
                False,
                found,
                "运行 paihuo init --refresh 将 cli:%s 加入 cli-targets.json。" % name,
            )
            continue
        add_target("cli:" + name, "standard", "cli", "ready", True, found, "")

    # 2. ACP targets (standard)
    acp_cfg_raw, acp_cfg_err = _load_optional_json_list(os.path.join(install_dir, "acp-targets.json"))
    if acp_cfg_err:
        add_target("config:acp-targets.json", "standard", "config", "error", True, acp_cfg_err, "修正 acp-targets.json 的 JSON 格式后重试。")
    acp_cfg_by_name: Dict[str, Dict[str, object]] = {}
    for entry in acp_cfg_raw:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
            acp_cfg_by_name[entry["name"].strip()] = entry
    acp_ex_raw, _ = _load_optional_json_list(ACP_EXAMPLE_PATH)
    acp_ex_by_name: Dict[str, Dict[str, object]] = {}
    for entry in acp_ex_raw:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
            acp_ex_by_name[entry["name"].strip()] = entry
    acp_names_ordered: List[str] = list(acp_cfg_by_name.keys())
    for name in acp_ex_by_name:
        if name not in acp_cfg_by_name:
            acp_names_ordered.append(name)
    for name in acp_names_ordered:
        configured = name in acp_cfg_by_name
        entry = acp_cfg_by_name.get(name) or acp_ex_by_name[name]
        cmd = entry.get("cmd")
        if not isinstance(cmd, str) or not cmd.strip():
            add_target("acp:" + name, "standard", "acp", "error", configured, "配置缺少 cmd 字段", "检查 acp-targets.json 中该条目的 cmd 字段。")
            continue
        cmd_str = cmd.strip()
        if name == "mock":
            bin_path = _resolve_cmd_path(cmd_str, install_dir, path_value)
            mock_script = os.path.join(install_dir, "examples", "mock_acp.py")
            if bin_path and os.path.isfile(mock_script):
                if configured:
                    add_target("acp:mock", "standard", "acp", "ready", True, mock_script, "")
                else:
                    add_target("acp:mock", "standard", "acp", "needs_config", False, mock_script, "在 acp-targets.json 中加入 mock 条目或运行 paihuo init。")
            else:
                add_target("acp:mock", "standard", "acp", "not_installed", configured, "缺少 Python 或 examples/mock_acp.py", "重新运行 install.sh 补齐示例文件。")
            continue
        if cmd_str == "npx":
            if not npx_path:
                add_target(
                    "acp:" + name,
                    "standard",
                    "acp",
                    "not_installed",
                    configured,
                    "未找到 npx",
                    "安装 Node.js（提供 npx）后即可使用 acp:%s。" % name,
                )
                continue
            auth_kind = "claude" if name.startswith("claude") else ("codex" if name.startswith("codex") else "")
            if auth_kind:
                authed, auth_detail, auth_fix = _check_cli_auth(auth_kind, base_home)
                if not authed:
                    add_target("acp:" + name, "standard", "acp", "needs_login", configured, "%s（%s）" % (npx_path, auth_detail), auth_fix)
                    continue
            if not configured:
                add_target(
                    "acp:" + name,
                    "standard",
                    "acp",
                    "needs_config",
                    False,
                    npx_path,
                    "参考 acp-targets.example.json 将 acp:%s 加入 acp-targets.json。" % name,
                )
                continue
            add_target("acp:" + name, "standard", "acp", "ready", True, npx_path, "")
            continue
        bin_path = _resolve_cmd_path(cmd_str, install_dir, path_value)
        if not bin_path:
            add_target("acp:" + name, "standard", "acp", "not_installed", configured, "未找到命令 %s" % cmd_str, "安装 %s 并确保其在 PATH 中。" % cmd_str)
            continue
        if os.path.basename(cmd_str) == "codebuddy":
            authed, auth_detail, auth_fix = _check_cli_auth("codebuddy", base_home)
            if auth_detail:
                bin_path = "%s（%s）" % (bin_path, auth_detail)
            if not authed:
                add_target("acp:" + name, "standard", "acp", "needs_login", configured, bin_path, auth_fix)
                continue
        add_target("acp:" + name, "standard", "acp", "ready" if configured else "needs_config", configured, bin_path, "" if configured else "将 acp:%s 加入 acp-targets.json。" % name)

    # 3. Vibe Island bridge (standard)
    if not island_path:
        add_target(
            "island",
            "standard",
            "island",
            "not_installed",
            False,
            "未安装 Vibe Island CLI（~/.vibe-island/bin/island）",
            "可选：安装 Vibe Island 后即可使用 Island 目标（不影响其他目标）。",
        )
    else:
        island_state = live_health.get("island")
        if island_state == "ok":
            add_target("island", "standard", "island", "ready", True, island_path, "")
        elif island_state == "not_running":
            add_target("island", "standard", "island", "not_running", True, "Vibe Island 应用未打开", "打开 Vibe Island 应用后即可使用（其他目标不受影响）。")
        elif island_state == "error":
            add_target("island", "standard", "island", "error", True, "Vibe Island CLI 响应异常", "重启 Vibe Island 应用后重试，或运行 paihuo logs 查看 stderr。")
        else:
            running = _is_vibe_island_app_running()
            if running is False:
                add_target("island", "standard", "island", "not_running", True, "Vibe Island 应用未打开", "打开 Vibe Island 应用后即可使用（其他目标不受影响）。")
            else:
                add_target("island", "standard", "island", "ready", True, island_path, "")

    # 4. Configured A2A targets (standard)
    a2a_raw, a2a_cfg_err = _load_optional_json_list(os.path.join(install_dir, "a2a-targets.json"))
    if a2a_cfg_err:
        add_target("config:a2a-targets.json", "standard", "config", "error", True, a2a_cfg_err, "修正 a2a-targets.json 的 JSON 格式后重试。")
    for entry in a2a_raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
            continue
        name = entry["name"].strip()
        url = entry.get("url")
        if not isinstance(url, str) or not url.strip():
            add_target("a2a:" + name, "standard", "a2a", "error", True, "配置缺少 url 字段", "检查 a2a-targets.json 中该条目的 url 字段。")
            continue
        has_tok, tok_detail = _token_source_present(entry, install_dir)
        if not has_tok:
            add_target("a2a:" + name, "standard", "a2a", "needs_login", True, tok_detail, "配置对应的 token_env 或 token_file 后重试。")
            continue
        add_target("a2a:" + name, "standard", "a2a", "ready", True, url.strip(), "")

    # 5. Configured Plugins (standard)
    plugins_raw, plugins_cfg_err = _load_optional_json_list(os.path.join(install_dir, "plugins.json"))
    if plugins_cfg_err:
        add_target("config:plugins.json", "standard", "config", "error", True, plugins_cfg_err, "修正 plugins.json 的 JSON 格式后重试。")
    live_plugins = live_targets_resp.get("plugins") if isinstance(live_targets_resp.get("plugins"), dict) else {}
    for entry in plugins_raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
            continue
        name = entry["name"].strip()
        live_state = live_plugins.get(name) if isinstance(live_plugins, dict) else None
        if isinstance(live_state, str) and live_state != "ok":
            add_target("plugin:" + name, "standard", "plugin", "error", True, live_state, "运行 paihuo check-plugin plugins/%s 排查清单与程序。" % name)
            continue
        manifest_path = os.path.join(install_dir, "plugins", name, "plugin.json")
        if not os.path.isfile(manifest_path):
            add_target("plugin:" + name, "standard", "plugin", "not_installed", True, "缺少 %s" % manifest_path, "将插件目录放到 plugins/%s 并确保包含 plugin.json。" % name)
            continue
        try:
            with open(manifest_path, "r", encoding="utf-8") as fh:
                manifest = json.load(fh)
        except (OSError, ValueError) as exc:
            add_target("plugin:" + name, "standard", "plugin", "error", True, "plugin.json 无效：%s" % exc, "修正 plugins/%s/plugin.json 后重试。" % name)
            continue
        cmd = manifest.get("cmd") if isinstance(manifest, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            add_target("plugin:" + name, "standard", "plugin", "error", True, "plugin.json 缺少 cmd 字段", "运行 paihuo check-plugin plugins/%s 查看详情。" % name)
            continue
        plugin_dir = os.path.join(install_dir, "plugins", name)
        bin_path = _resolve_cmd_path(cmd, plugin_dir, path_value)
        if not bin_path:
            add_target("plugin:" + name, "standard", "plugin", "not_installed", True, "未找到插件命令 %s" % cmd.strip(), "安装该命令或修正 plugins/%s/plugin.json 中的 cmd。" % name)
            continue
        add_target("plugin:" + name, "standard", "plugin", "ready", True, bin_path, "")

    # 6. Configured Peer Nodes (standard)
    nodes_raw, nodes_cfg_err = _load_optional_json_list(os.path.join(install_dir, "nodes.json"))
    if nodes_cfg_err:
        add_target("config:nodes.json", "standard", "config", "error", True, nodes_cfg_err, "修正 nodes.json 的 JSON 格式后重试。")
    live_nodes = live_targets_resp.get("nodes") if isinstance(live_targets_resp.get("nodes"), dict) else {}
    for entry in nodes_raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
            continue
        name = entry["name"].strip()
        url = entry.get("url")
        if not isinstance(url, str) or not url.strip():
            add_target("node:" + name, "standard", "node", "error", True, "配置缺少 url 字段", "检查 nodes.json 中该条目的 url 字段。")
            continue
        has_tok, tok_detail = _token_source_present(entry, install_dir)
        if not has_tok:
            add_target("node:" + name, "standard", "node", "needs_login", True, tok_detail, "配置节点密钥对应的 token_env 或 token_file 后重试。")
            continue
        live_state = live_nodes.get(name) if isinstance(live_nodes, dict) else None
        if isinstance(live_state, str) and live_state != "ok":
            add_target("node:" + name, "standard", "node", "error", True, live_state, "检查远端节点连通性与密钥配置。")
            continue
        add_target("node:" + name, "standard", "node", "ready", True, url.strip(), "")

    # 7. Experimental bridges (loopback CDP / web login state)
    # grokbot:desktop
    if not _experimental_env_enabled("grokbot"):
        add_target("grokbot:desktop", "experimental", "grokbot", "disabled", False, "已通过 PAIHUO_EXPERIMENTAL 禁用", "如需启用，请调整 PAIHUO_EXPERIMENTAL 环境变量。")
    elif "grokbot" in live_exp_errors:
        add_target("grokbot:desktop", "experimental", "grokbot", "error", False, live_exp_errors["grokbot"], "查看 paihuo logs 或检查 grokbot_desktop.py（不影响标准目标）。")
    else:
        gb_mod = os.path.join(install_dir, "grokbot_desktop.py")
        gb_app = os.environ.get("GROKBOT_APP") or "/Applications/Grok Bot.app"
        if not os.path.isfile(gb_mod) or not os.path.exists(gb_app):
            add_target("grokbot:desktop", "experimental", "grokbot", "not_installed", False, "未安装 Grok Bot 应用或桥接模块（%s）" % gb_app, "可选：安装 Grok Bot 桌面应用后启用（不影响标准目标）。")
        else:
            gb_port = _safe_cdp_port("GROKBOT_CDP_PORT", 9333)
            if gb_port is not None and port_listening(gb_port, timeout=0.15):
                add_target("grokbot:desktop", "experimental", "grokbot", "ready", True, "本地 CDP 调试端口 %d 已就绪" % gb_port, "")
            else:
                add_target("grokbot:desktop", "experimental", "grokbot", "ready", True, "已安装（调用时自动以本地调试端口启动，请确保应用已登录）", "")

    # gemini:web
    if not _experimental_env_enabled("gemini"):
        add_target("gemini:web", "experimental", "gemini", "disabled", False, "已通过 PAIHUO_EXPERIMENTAL 禁用", "如需启用，请调整 PAIHUO_EXPERIMENTAL 环境变量。")
    elif "gemini" in live_exp_errors:
        add_target("gemini:web", "experimental", "gemini", "error", False, live_exp_errors["gemini"], "查看 paihuo logs 或检查 gemini_web.py（不影响标准目标）。")
    else:
        gw_mod = os.path.join(install_dir, "gemini_web.py")
        chrome_bin = os.environ.get("GEMINI_CHROME_BIN") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        has_cdp_env = bool(os.environ.get("GEMINI_CDP_PORT") or os.environ.get("GEMINI_CDP_WS_URL"))
        if not os.path.isfile(gw_mod) or (not os.path.exists(chrome_bin) and not has_cdp_env):
            add_target("gemini:web", "experimental", "gemini", "not_installed", False, "未找到 Chrome 或 gemini_web.py（%s）" % chrome_bin, "可选：安装 Google Chrome 或设置 GEMINI_CDP_PORT / GEMINI_CDP_WS_URL。")
        else:
            gw_port = _safe_cdp_port("GEMINI_CDP_PORT", 9222)
            gw_profile = os.environ.get("GEMINI_CHROME_PROFILE") or os.path.join(install_dir, "chrome-profile")
            gw_ready = (
                bool(os.environ.get("GEMINI_CDP_WS_URL"))
                or (gw_port is not None and port_listening(gw_port, timeout=0.15))
                or _nonempty_dir(gw_profile)
            )
            if gw_ready:
                add_target("gemini:web", "experimental", "gemini", "ready", True, "已检测到 Chrome CDP 或登录配置目录", "")
            else:
                add_target(
                    "gemini:web",
                    "experimental",
                    "gemini",
                    "needs_login",
                    False,
                    "未检测到已初始化的 Chrome 登录目录（%s）" % gw_profile,
                    "运行 python3 %s launch 打开专用 Chrome 并登录 gemini.google.com。" % gw_mod,
                )

    # doubao:desktop
    if not _experimental_env_enabled("doubao"):
        add_target("doubao:desktop", "experimental", "doubao", "disabled", False, "已通过 PAIHUO_EXPERIMENTAL 禁用", "如需启用，请调整 PAIHUO_EXPERIMENTAL 环境变量。")
    elif "doubao" in live_exp_errors:
        add_target("doubao:desktop", "experimental", "doubao", "error", False, live_exp_errors["doubao"], "查看 paihuo logs 或检查 doubao_desktop.py（不影响标准目标）。")
    else:
        db_mod = os.path.join(install_dir, "doubao_desktop.py")
        env_db_app = os.environ.get("DOUBAO_APP")
        if env_db_app:
            db_app_found = env_db_app if os.path.exists(env_db_app) else ""
        else:
            db_app_found = ""
            for candidate in DEFAULT_DOUBAO_APPS:
                expanded = os.path.expanduser(candidate)
                if os.path.exists(expanded):
                    db_app_found = expanded
                    break
        if not os.path.isfile(db_mod) or not db_app_found:
            add_target("doubao:desktop", "experimental", "doubao", "not_installed", False, "未安装豆包桌面应用或 doubao_desktop.py", "可选：安装豆包工作/桌面端后启用（实验性目标，不保证长期维护）。")
        else:
            db_port = _safe_cdp_port("DOUBAO_CDP_PORT", 9334)
            db_profile = os.environ.get("DOUBAO_PROFILE") or os.path.join(install_dir, "doubao-profile")
            db_ready = (db_port is not None and port_listening(db_port, timeout=0.15)) or _nonempty_dir(db_profile)
            if db_ready:
                add_target("doubao:desktop", "experimental", "doubao", "ready", True, "已检测到调试端口或配置目录", "")
            else:
                add_target(
                    "doubao:desktop",
                    "experimental",
                    "doubao",
                    "needs_login",
                    False,
                    "未检测到豆包桌面端登录配置目录（%s）" % db_profile,
                    "首次使用请先打开豆包桌面端并登录账号（实验性目标，不保证长期维护）。",
                )

    if live_health and started_server(install_dir) == NEW_SERVER:
        items = [_as_new_server_has_it(item, live_health) for item in items]
    return {"targets": items, "summary": _build_scan_summary(items)}


def _as_new_server_has_it(item: Dict[str, object], health: Dict[str, object]) -> Dict[str, object]:
    """The new server has no bridges yet, and it counts in /health what it has."""
    kind, counts = str(item["kind"]), health.get("targets")
    is_there = isinstance(counts, dict) and bool(counts.get(kind))
    if kind not in EXPERIMENTAL_KINDS or is_there or item["status"] == "not_installed":
        return item
    said = {"detail": "新版服务还不支持", "fix": "要用它，先换回 Python 版：paihuo server python。"}
    return dict(item, status="disabled", status_label=TARGET_STATUS_LABELS["disabled"], **said)


def _print_scan_targets(scan_result: Dict[str, object]) -> None:
    targets = scan_result.get("targets")
    summary = scan_result.get("summary")
    if not isinstance(targets, list):
        return
    for tier, heading in (("standard", "[Standard 标准目标]"), ("experimental", "[Experimental 实验性目标]")):
        group = [item for item in targets if isinstance(item, dict) and item.get("tier") == tier]
        if not group:
            continue
        say(heading)
        for item in group:
            label = str(item.get("status_label") or item.get("status") or "")
            tid = str(item.get("id") or "")
            detail = str(item.get("detail") or "")
            fix = str(item.get("fix") or "")
            line = "  [%s] %s" % (label, tid)
            if detail:
                line += "  %s" % detail
            say(line)
            if fix:
                say("      修复：%s" % fix)
    if isinstance(summary, dict):
        say(
            "汇总：共 %d 项（可用 %d / 缺登录 %d / 未安装 %d / 未启动 %d / 未配置 %d / 已禁用 %d / 异常 %d）"
            % (
                int(summary.get("total") or 0),
                int(summary.get("ready") or 0),
                int(summary.get("needs_login") or 0),
                int(summary.get("not_installed") or 0),
                int(summary.get("not_running") or 0),
                int(summary.get("needs_config") or 0),
                int(summary.get("disabled") or 0),
                int(summary.get("error") or 0),
            )
        )


def open_private(path: str, flags: int):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600)
    try:
        return os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


def atomic_write(path: str, content: Union[str, bytes], mode: int = 0o600) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".paihuo-tmp-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8") if isinstance(content, str) else content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def service_meta_path(install_dir: str) -> str:
    return os.path.join(install_dir, "service.json")


def pid_file_path(install_dir: str) -> str:
    return os.path.join(install_dir, "paihuo.pid")


def read_service_meta(install_dir: str) -> Dict[str, object]:
    path = service_meta_path(install_dir)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_service_meta(install_dir: str, meta: Dict[str, object]) -> None:
    allowed = ("port", "mode", "python", "label", "bin_path", "written", "server", "fallback", "switching")
    clean = {k: meta[k] for k in allowed if k in meta and meta[k] is not None}
    atomic_write(service_meta_path(install_dir), json.dumps(clean, ensure_ascii=False, indent=2) + "\n", mode=0o600)


def last_written(install_dir: str) -> Dict[str, object]:
    """Python, port and PATH that paihuo last wrote into the service file, as far as service.json says.

    Only the start of a service changes them: `setup --no-start` and a plain process change the settings
    next to them, but not that file. Versions before this entry did not keep the PATH.
    """
    meta = read_service_meta(install_dir)
    written = meta.get("written")
    return written if isinstance(written, dict) else {k: meta[k] for k in ("python", "port") if k in meta}


def chosen_server(install_dir: str) -> str:
    """What the user has chosen with `paihuo server`. No other command changes it."""
    return NEW_SERVER if read_service_meta(install_dir).get("server") == NEW_SERVER else PYTHON_SERVER


def server_command(
    install_dir: str, python_bin: str, server: str = PYTHON_SERVER, check: Optional[Sequence[str]] = None
) -> List[str]:
    """What to start for the service or, with the arguments of a check, for `check-plugin`.

    Everything that starts a server asks here. The new one gets the path of paihuo.py as well: that is how this
    command finds the process of a folder, also in a version that knows only the Python server.
    """
    python_code = os.path.join(install_dir, "paihuo.py")
    app = os.path.join(install_dir, APP_FOLDER)
    is_new = server == NEW_SERVER
    program = [os.path.join(app, APP_PROGRAM), os.path.join(app, APP_CODE)] if is_new else [python_bin, python_code]
    if check is not None:
        return program + ["--check-plugin"] + list(check)
    return program + (["--instead-of", python_code] if is_new else [])


def server_environment(server: str = PYTHON_SERVER) -> Dict[str, str]:
    """The variables of this terminal for a server. NODE_OPTIONS is for the user's own Node, not for ours."""
    return {k: v for k, v in os.environ.items() if server != NEW_SERVER or k != "NODE_OPTIONS"}


def look_at_app(app: str) -> Tuple[Dict[str, str], str]:
    """({version, node, platform} of the new server in this folder, "" or why it cannot start)."""
    name = os.path.basename(app)
    if not os.path.isdir(app):
        return {}, "%s/ 不在了" % name
    program, code = os.path.join(app, APP_PROGRAM), os.path.join(app, APP_CODE)
    missing = [os.path.basename(path) for path in (program, code) if not os.path.isfile(path)]
    if missing:
        return {}, "%s/ 里缺少 %s" % (name, "、".join(missing))
    options = {"stdin": subprocess.DEVNULL, "capture_output": True, "encoding": "utf-8", "errors": "replace"}
    try:
        done = subprocess.run(
            [program, code, "--version"], cwd=app, env=server_environment(NEW_SERVER), timeout=APP_VERSION_SEC, **options
        )
    except subprocess.TimeoutExpired:
        return {}, "它 %d 秒没有回答 --version" % APP_VERSION_SEC
    except OSError as exc:
        return {}, "它在这台电脑上启动不了（%s）" % (exc.strerror or type(exc).__name__)
    found = APP_VERSION.fullmatch(done.stdout.strip())
    if done.returncode == 0 and found:
        return dict(zip(("version", "node", "platform"), found.groups())), ""
    if done.returncode == EXIT_USAGE and done.stderr.startswith("usage: "):  # It does not know --version yet.
        return {}, "它太旧了，请重新做一个"
    said = reason_in((done.stderr.strip() or done.stdout).splitlines()) or "退出码 %d" % done.returncode
    return {}, "它启动不了（%s）" % said


def reason_in(lines: Sequence[str]) -> str:
    """The line that says why a program has ended: the last one. If that is of a trace of Node, it is further up."""
    said = [line for line in lines if line.strip()]
    if said and said[-1].startswith(NODE_TRACE):
        others = [line for line in said if not line.startswith(NODE_TRACE)]
        said = [line for line in others if NODE_ERROR.match(line)] or others or said
    return said[-1][:200] if said else ""


def end_of_log(lines: Sequence[str], limit: int = 5) -> str:
    """The last lines, or the first ones of the trace of Node that is there."""
    begin = max(0, len(lines) - limit)
    if lines and lines[-1].startswith(NODE_TRACE):
        reason = reason_in(lines)
        begin = max(number for number, line in enumerate(lines) if line.startswith(reason))
    return "\n".join(lines[begin : begin + limit])


def usable_server(install_dir: str) -> Tuple[str, str]:
    """(the server to start, why it is not the one that was chosen or "").

    Without app/, or with a broken one, that is the Python version: paihuo has to start in any case.
    """
    if chosen_server(install_dir) == PYTHON_SERVER:
        return PYTHON_SERVER, ""
    _found, problem = look_at_app(os.path.join(install_dir, APP_FOLDER))
    return (PYTHON_SERVER, problem) if problem else (NEW_SERVER, "")


def started_server(install_dir: str) -> str:
    """The server that the last start of the service has started."""
    return PYTHON_SERVER if read_service_meta(install_dir).get("fallback") else chosen_server(install_dir)


def server_fields(install_dir: str, look: bool = False) -> Dict[str, object]:
    """Which server the last start took, and what the user has to know of it. Empty as long as nobody wants the new one.

    With `look`, also whether the next start could take the new one.
    """
    if read_service_meta(install_dir).get("switching"):  # It is under way, or somebody has killed the command.
        note = "换服务没有做完（还在换，或者中途断了），现在用的是哪个说不准。如果是中途断了："
        wanted = "新版服务" if chosen_server(install_dir) == NEW_SERVER else " Python 版服务"
        return {"server": None, "server_note": note + "运行 paihuo restart 会启动%s，也可以重新换一次。" % wanted}
    if chosen_server(install_dir) == PYTHON_SERVER:
        return {}
    server, note = started_server(install_dir), None
    if server == PYTHON_SERVER:
        reason = read_service_meta(install_dir).get("fallback")
        note = "新版服务没有启动，用的是 Python 版。原因：%s。再试一次：paihuo restart；" % reason
        note += "重新装：paihuo server ts <压缩包>；不再用新版：paihuo server python。"
    elif look:
        problem = usable_server(install_dir)[1]
        if problem:
            note = "新版服务坏了，下次启动会用 Python 版。原因：%s。重新装：paihuo server ts <压缩包>。" % problem
    return {"server": server, "server_note": note}


def server_for_once(install_dir: str) -> Tuple[str, Dict[str, object]]:
    """(the server for `serve` and `check-plugin`, what server_fields() says of it). They do not touch service.json."""
    server, problem = usable_server(install_dir)
    if chosen_server(install_dir) == PYTHON_SERVER:
        return server, {}
    note = "新版服务用不了，这次用的是 Python 版。原因：%s。" % problem if problem else None
    if note:
        err_say("[!] " + note)
    return server, {"server": server, "server_note": note}


def effective_port(install_dir: str, explicit_port: Optional[object] = None) -> int:
    if explicit_port is not None:
        return validate_port(explicit_port)
    env_port = os.environ.get("PAIHUO_PORT")
    if env_port is not None and env_port.strip() != "":
        return validate_port(env_port)
    meta = read_service_meta(install_dir)
    if "port" in meta:
        return validate_port(meta["port"])
    return DEFAULT_PORT


def effective_label(install_dir: str, explicit_label: Optional[str] = None, platform_name: Optional[str] = None) -> str:
    if explicit_label is not None:
        return validate_label(explicit_label)
    env_label = os.environ.get("PAIHUO_SERVICE_LABEL", "").strip()
    if env_label:
        return validate_label(env_label)
    meta = read_service_meta(install_dir)
    meta_label = meta.get("label")
    if isinstance(meta_label, str) and meta_label.strip():
        return validate_label(meta_label)
    return default_label(platform_name=platform_name)


def is_lock_held(install_dir: str) -> bool:
    lock_path = os.path.join(install_dir, "paihuo.lock")
    if not os.path.exists(lock_path):
        return False
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    except OSError:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def port_listening(port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def http_get_json(
    port: int, path: str, key: Optional[str] = None, timeout: float = 2.0
) -> Tuple[Optional[int], object]:
    """Query loopback directly via http.client so http_proxy/ALL_PROXY never interfere."""
    conn: Optional[http.client.HTTPConnection] = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        headers: Dict[str, str] = {}
        if key:
            headers["Authorization"] = "Bearer " + key
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read(HTTP_BODY_MAX).decode("utf-8", "replace")
        try:
            payload: object = json.loads(body)
        except ValueError:
            payload = body
        return resp.status, payload
    except (OSError, http.client.HTTPException, UnicodeEncodeError):
        return None, None
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


EXPERIMENTAL_TARGET_PREFIXES = ("grokbot:", "gemini:", "doubao:")


def _parse_targets_items(targets_payload: object) -> List[Dict[str, object]]:
    if not isinstance(targets_payload, dict):
        return []
    raw_stdout = targets_payload.get("stdout")
    parsed: object = None
    if isinstance(raw_stdout, str) and raw_stdout.strip():
        try:
            parsed = json.loads(raw_stdout)
        except ValueError:
            return []
    elif isinstance(targets_payload.get("targets"), list):
        parsed = targets_payload
    if not isinstance(parsed, dict):
        return []
    items = parsed.get("targets")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def extract_target_ids(targets_payload: object) -> List[str]:
    ids: List[str] = []
    for item in _parse_targets_items(targets_payload):
        tid = item.get("id")
        if isinstance(tid, str) and tid:
            ids.append(tid)
    return ids


def extract_targets_by_tier(targets_payload: object) -> Dict[str, List[str]]:
    grouped: Dict[str, List[str]] = {"standard": [], "experimental": []}
    for item in _parse_targets_items(targets_payload):
        tid = item.get("id")
        if not isinstance(tid, str) or not tid:
            continue
        tier = item.get("tier")
        if tier not in ("standard", "experimental"):
            bare_id = tid.split("/", 1)[1] if "/" in tid else tid
            tier = "experimental" if bare_id.startswith(EXPERIMENTAL_TARGET_PREFIXES) else "standard"
        grouped[str(tier)].append(tid)
    return grouped


def extract_experimental_errors(targets_payload: object) -> Dict[str, str]:
    if not isinstance(targets_payload, dict):
        return {}
    raw = targets_payload.get("experimental")
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, str) and k and v
    }


def describe_port_holder(port: int) -> str:
    lsof = shutil.which("lsof")
    if lsof:
        try:
            done = subprocess.run(
                [lsof, "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=3,
            )
            lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
            if len(lines) >= 2:
                parts = lines[1].split()
                if len(parts) >= 2:
                    return "%s (PID %s)" % (parts[0], parts[1])
                return lines[1]
        except (OSError, subprocess.SubprocessError):
            pass
    ss_bin = shutil.which("ss")
    if ss_bin:
        try:
            done = subprocess.run(
                [ss_bin, "-ltnp", "sport = :%d" % port],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=3,
            )
            for line in done.stdout.splitlines()[1:]:
                if line.strip():
                    match = re.search(r'users:\(\("([^"]+)",pid=(\d+)', line)
                    if match:
                        return "%s (PID %s)" % (match.group(1), match.group(2))
                    return line.strip()[:120]
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def read_tail_lines(path: str, limit: int = 20, begin: int = 0) -> List[str]:
    """The last lines of a file, but none from before the byte `begin`."""
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            begin = begin if begin <= size else 0  # Somebody has emptied the file.
            start = max(begin, size - LOG_TAIL_MAX_BYTES)
            fh.seek(start)
            data = fh.read()
        text = data.decode("utf-8", "replace")
        lines = text.splitlines()
        if start > begin and lines:
            lines = lines[1:]
        return lines[-limit:]
    except OSError:
        return []


def diagnose_stderr(
    install_dir: str, port: int, extra_lines: Optional[Sequence[str]] = None, log_begin: int = 0
) -> Tuple[str, List[str], List[str]]:
    log = os.path.join(install_dir, "stderr.log")
    tail = list(extra_lines) if extra_lines else read_tail_lines(log, 20, log_begin)
    joined = "\n".join(tail)
    lower = joined.lower()
    if "address already in use" in lower or ("cannot listen on" in lower and "in use" in lower):
        return (
            "端口 %d 已被其他程序占用，服务无法启动。" % port,
            [
                "换一个端口重新启动，例如：paihuo start --port %d" % (port + 1 if port < 65535 else port - 1),
                "或先停掉占用端口 %d 的程序后重试。" % port,
            ],
            tail,
        )
    if "another paihuo is already running" in lower:
        return (
            "目录 %s 下已经有一个 paihuo 在运行。" % install_dir,
            [
                "运行 paihuo status 查看现有服务状态。",
                "如需重启，请运行 paihuo restart。",
            ],
            tail,
        )
    if "the program flock is missing" in lower:
        return (
            "系统里没有 flock 这个程序，新版服务启动不了。",
            ["装上 util-linux 后重试，例如：sudo apt install util-linux。", "或换回 Python 版：paihuo server python。"],
            tail,
        )
    if "permissionerror" in lower or "permission denied" in lower:
        return (
            "没有足够权限访问运行目录或端口（%s）。" % install_dir,
            [
                "请确认目录归当前用户所有且可写。",
                "不要使用需要管理员权限的 1024 以下端口，建议使用 8977 或其他高位端口。",
            ],
            tail,
        )
    if "paihuo_folders" in lower:
        return (
            "环境变量 PAIHUO_FOLDERS 配置有误，服务拒绝启动。",
            ["每一项都必须是已存在的目录，且为绝对路径或以 ~ 开头（多个目录用 : 分隔）。"],
            tail,
        )
    if "paihuo_keep_days" in lower:
        return (
            "环境变量 PAIHUO_KEEP_DAYS 配置有误，服务拒绝启动。",
            ["请设置为非负整数天数（0 表示保留全部会话）。"],
            tail,
        )
    if "paihuo_port" in lower:
        return (
            "环境变量 PAIHUO_PORT 无效，服务拒绝启动。",
            ["请设置为 1 到 65535 之间的整数。"],
            tail,
        )
    if "api-key.txt is empty" in lower:
        return (
            "密钥文件 %s 为空，服务拒绝启动。" % os.path.join(install_dir, "api-key.txt"),
            ["删除该空文件后运行 paihuo init 重新生成密钥。"],
            tail,
        )
    return (
        "paihuo 服务未能按时就绪（端口 %d）。" % port,
        [
            "运行 paihuo logs 查看详细错误日志。",
            "运行 paihuo doctor 做一次全面排查。",
        ],
        tail,
    )


def read_api_key(install_dir: str) -> str:
    key_path = os.path.join(install_dir, "api-key.txt")
    if not os.path.exists(key_path):
        raise CliError(
            "找不到密钥文件：%s" % key_path,
            hints=["请先运行 paihuo init 初始化配置。"],
            code="key_missing",
        )
    try:
        with open(key_path, "r", encoding="utf-8") as fh:
            key = fh.read().strip()
    except OSError as exc:
        raise CliError(
            "无法读取密钥文件：%s" % key_path,
            detail=str(exc),
            hints=["请检查文件权限，确保当前用户可读。"],
            code="permission_denied",
        )
    except UnicodeDecodeError:  # Its text names a byte of the file.
        raise CliError(
            "密钥文件不是 UTF-8 文本：%s" % key_path,
            hints=["请删除该文件后运行 paihuo init（或重新运行安装脚本）重新生成。"],
            code="key_invalid",
        ) from None
    if not key:
        raise CliError(
            "密钥文件是空的：%s" % key_path,
            hints=["请删除该空文件后运行 paihuo init（或重新运行安装脚本）重新生成。"],
            code="key_empty",
        )
    return key


def mask_key(key: str) -> str:
    if len(key) >= 12:
        return "%s...%s" % (key[:4], key[-4:])
    return "****"


def validate_json_list_file(path: str) -> List[object]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise CliError(
            "配置文件 JSON 格式有误：%s（第 %d 行第 %d 列）。" % (path, exc.lineno, exc.colno),
            detail=exc.msg,
            hints=["请修正该文件的 JSON 语法，或备份后删除该文件再运行 paihuo init。"],
            code="invalid_config",
            extra={"config_path": path},
        )
    except OSError as exc:
        raise CliError(
            "无法读取配置文件：%s" % path,
            detail=str(exc),
            hints=["请检查该文件是否存在且当前用户有读取权限。"],
            code="permission_denied",
        )
    if not isinstance(data, list):
        raise CliError(
            "配置文件顶层必须是 JSON 数组 [...]：%s" % path,
            hints=["请将文件内容改为 JSON 数组格式，或备份后删除再运行 paihuo init。"],
            code="invalid_config",
            extra={"config_path": path},
        )
    return data


def ensure_api_key(install_dir: str) -> bool:
    """Create api-key.txt (0600) if missing; validate non-empty and tighten permissions."""
    key_path = os.path.join(install_dir, "api-key.txt")
    if not os.path.exists(key_path):
        key = secrets.token_urlsafe(32)
        try:
            with open_private(key_path, os.O_EXCL) as fh:
                fh.write(key + "\n")
            os.chmod(key_path, 0o600)
            return True
        except FileExistsError:
            pass
    key = read_api_key(install_dir)
    try:
        mode = os.stat(key_path).st_mode
        if mode & 0o077:
            os.chmod(key_path, 0o600)
    except OSError as exc:
        raise CliError(
            "无法将密钥文件权限收紧为仅本人可读写（600）：%s" % key_path,
            detail=str(exc),
            code="permission_denied",
        )
    if not key:
        raise CliError("密钥文件是空的：%s" % key_path, code="key_empty")
    return False


def init_config(
    install_dir: str,
    python_bin: Optional[str] = None,
    refresh: bool = False,
    search_path: Optional[str] = None,
    home: Optional[str] = None,
) -> Dict[str, object]:
    """Initialize state directories, secret key, and target config files idempotently."""
    py_bin = python_bin or default_python_bin()
    try:
        os.makedirs(install_dir, exist_ok=True)
        for sub in ("logs", "workspace"):
            sub_path = os.path.join(install_dir, sub)
            os.makedirs(sub_path, mode=0o700, exist_ok=True)
            try:
                os.chmod(sub_path, 0o700)
            except OSError:
                pass
    except PermissionError as exc:
        raise CliError(
            "没有写入安装目录的权限：%s" % install_dir,
            detail=str(exc),
            hints=["请确认目录归当前用户所有且可写，或改用 --dir 指定其他目录。"],
            code="permission_denied",
        )

    try:
        key_created = ensure_api_key(install_dir)
    except PermissionError as exc:
        raise CliError(
            "没有写入密钥文件的权限：%s" % os.path.join(install_dir, "api-key.txt"),
            detail=str(exc),
            hints=["请确认目录归当前用户所有且可写，或改用 --dir 指定其他目录。"],
            code="permission_denied",
        )
    tools = detect_local_tools(search_path=search_path, home=home)
    created_files: List[str] = []
    updated_files: List[str] = []
    added_clis: List[str] = []

    try:
        acp_path = os.path.join(install_dir, "acp-targets.json")
        if not os.path.exists(acp_path):
            mock_path = os.path.join(install_dir, "examples", "mock_acp.py")
            if os.path.isfile(mock_path):
                acp_data: List[Dict[str, object]] = [
                    {
                        "name": "mock",
                        "cmd": py_bin,
                        "args": ["examples/mock_acp.py"],
                        "permission": "work",
                    }
                ]
            else:
                acp_data = []
            atomic_write(acp_path, json.dumps(acp_data, ensure_ascii=False, indent=2) + "\n", mode=0o600)
            created_files.append("acp-targets.json")

        cli_entries = [
            {key: value for key, value in item.items() if key != "path"}
            for item in tools["clis"]  # type: ignore[union-attr]
        ]
        cli_path = os.path.join(install_dir, "cli-targets.json")
        if not os.path.exists(cli_path):
            atomic_write(cli_path, json.dumps(cli_entries, ensure_ascii=False, indent=2) + "\n", mode=0o600)
            created_files.append("cli-targets.json")
            added_clis = [str(item["name"]) for item in cli_entries]
        elif refresh:
            existing = validate_json_list_file(cli_path)
            existing_names = {
                item.get("name") for item in existing if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
            for entry in cli_entries:
                if entry["name"] not in existing_names:
                    existing.append(entry)
                    added_clis.append(str(entry["name"]))
            if added_clis:
                atomic_write(cli_path, json.dumps(existing, ensure_ascii=False, indent=2) + "\n", mode=0o600)
                updated_files.append("cli-targets.json")

        for name in ("a2a-targets.json", "nodes.json", "plugins.json"):
            cfg_path = os.path.join(install_dir, name)
            if not os.path.exists(cfg_path):
                atomic_write(cfg_path, "[]\n", mode=0o600)
                created_files.append(name)
    except PermissionError as exc:
        raise CliError(
            "没有写入配置目录的权限：%s" % install_dir,
            detail=str(exc),
            hints=["请确认目录归当前用户所有且可写，或改用 --dir 指定其他目录。"],
            code="permission_denied",
        )

    for name in CONFIG_FILES:
        validate_json_list_file(os.path.join(install_dir, name))

    return {
        "key_created": key_created,
        "created_files": created_files,
        "updated_files": updated_files,
        "added_clis": added_clis,
        "tools": tools,
    }


def install_cli_wrapper(install_dir: str, bin_dir: str, python_bin: str) -> str:
    wrapper_path = os.path.join(bin_dir, "paihuo")
    cli_script = os.path.join(install_dir, "paihuo_cli.py")
    content = (
        "#!/bin/sh\n"
        "%s\n"
        'exec %s %s "$@"\n' % (WRAPPER_MARKER, shlex.quote(python_bin), shlex.quote(cli_script))
    )
    try:
        os.makedirs(bin_dir, exist_ok=True)
        atomic_write(wrapper_path, content, mode=0o755)
    except PermissionError as exc:
        raise CliError(
            "没有写入命令行入口目录的权限：%s" % bin_dir,
            detail=str(exc),
            hints=["请确认目录归当前用户所有且可写，或改用 --bin-dir 指定其他目录。"],
            code="permission_denied",
        )
    return wrapper_path


def _norm_path_entries(raw_path: str) -> set:
    entries = set()
    for part in raw_path.split(os.pathsep):
        if part:
            entries.add(os.path.normpath(os.path.expanduser(part)))
    return entries


def _choose_rc_file(home: str, shell_env: Optional[str] = None, platform_name: Optional[str] = None) -> str:
    shell = shell_env if shell_env is not None else os.environ.get("SHELL", "")
    plat = platform_name or platform.system()
    if shell.endswith("zsh") or (plat == "Darwin" and not shell.endswith("bash")):
        return os.path.join(home, ".zshrc")
    if shell.endswith("bash"):
        return os.path.join(home, ".bashrc")
    zshrc = os.path.join(home, ".zshrc")
    if os.path.exists(zshrc):
        return zshrc
    return os.path.join(home, ".bashrc")


def _escape_double_quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")


def ensure_bin_in_shell_rc(
    bin_dir: str,
    home: Optional[str] = None,
    current_path: Optional[str] = None,
    no_edit: bool = False,
    shell_env: Optional[str] = None,
    platform_name: Optional[str] = None,
) -> Dict[str, object]:
    base_home = home or default_home()
    path_val = os.environ.get("PATH", "") if current_path is None else current_path
    norm_bin = os.path.normpath(os.path.expanduser(bin_dir))
    if norm_bin in _norm_path_entries(path_val):
        return {"in_path": True, "rc_file": None, "updated": False, "manual_line": None}

    if "\n" in norm_bin or "\r" in norm_bin:
        return {"in_path": False, "rc_file": None, "updated": False, "manual_line": None}

    export_line = 'export PATH="%s:$PATH"' % _escape_double_quoted(norm_bin)
    if no_edit:
        return {"in_path": False, "rc_file": None, "updated": False, "manual_line": export_line}

    rc_file = _choose_rc_file(base_home, shell_env=shell_env, platform_name=platform_name)
    block = "%s\n%s\n%s\n" % (PATH_BLOCK_START, export_line, PATH_BLOCK_END)
    try:
        existing = ""
        if os.path.exists(rc_file):
            with open(rc_file, "r", encoding="utf-8", errors="replace") as fh:
                existing = fh.read()
        if PATH_BLOCK_START in existing:
            return {"in_path": False, "rc_file": rc_file, "updated": False, "manual_line": export_line}
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        prefix = "" if not existing else sep + "\n"
        with open(rc_file, "a", encoding="utf-8") as fh:
            fh.write(prefix + block)
        return {"in_path": False, "rc_file": rc_file, "updated": True, "manual_line": export_line}
    except OSError:
        return {"in_path": False, "rc_file": rc_file, "updated": False, "manual_line": export_line}


def _strip_marker_block(text: str) -> Tuple[str, bool]:
    pattern = re.compile(
        r"\n?" + re.escape(PATH_BLOCK_START) + r"\n.*?\n" + re.escape(PATH_BLOCK_END) + r"\n?",
        re.S,
    )
    new_text, count = pattern.subn("\n", text)
    if not count:
        return text, False
    new_text = re.sub(r"\n{3,}", "\n\n", new_text)
    if text and not text.startswith("\n"):
        new_text = new_text.lstrip("\n")
    return new_text, True


def remove_shell_rc_block(home: Optional[str] = None) -> List[str]:
    base_home = home or default_home()
    cleaned: List[str] = []
    for name in (".zshrc", ".bashrc", ".bash_profile"):
        rc_path = os.path.join(base_home, name)
        if not os.path.isfile(rc_path):
            continue
        try:
            with open(rc_path, "r", encoding="utf-8", errors="replace") as fh:
                old = fh.read()
            new, changed = _strip_marker_block(old)
            if changed:
                mode = os.stat(rc_path).st_mode & 0o777
                atomic_write(rc_path, new, mode=mode)
                cleaned.append(rc_path)
        except OSError:
            continue
    return cleaned


def choose_service_mode(no_service: bool = False, platform_name: Optional[str] = None) -> Tuple[str, Optional[str]]:
    if no_service:
        return "background", None
    plat = platform_name or platform.system()
    if plat == "Darwin":
        if shutil.which("launchctl"):
            return "launchd", None
        return "background", "未找到 launchctl，已改为后台进程模式启动。"
    if plat == "Linux":
        if shutil.which("systemctl"):
            try:
                done = subprocess.run(
                    ["systemctl", "--user", "show-environment"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if done.returncode == 0:
                    return "systemd", None
            except (OSError, subprocess.SubprocessError):
                pass
        return (
            "background",
            "当前 Linux 环境未启用 systemd 用户服务，已自动改为后台进程模式启动（重启电脑后运行 paihuo start 即可重新拉起）。",
        )
    return "background", "当前系统不支持托管用户服务，已改为后台进程模式启动。"


def check_port_available_for_start(install_dir: str, port: int, allow_owned: bool = True) -> None:
    if not port_listening(port):
        return
    if allow_owned and is_lock_held(install_dir):
        return
    health_status, health_data = http_get_json(port, "/health", timeout=HEALTH_REPLY_SEC)
    holder = describe_port_holder(port)
    alt_port = port + 1 if port < 65535 else port - 1
    extra: Dict[str, object] = {"port": port, "suggested_port": alt_port}
    if holder:
        extra["holder"] = holder
    if health_status == 200 and isinstance(health_data, dict) and health_data.get("status") == "ok":
        who = "（%s）" % holder if holder else ""
        raise CliError(
            "端口 %d 上已经运行着另一个目录的 paihuo 服务%s，不会覆盖它。" % (port, who),
            hints=[
                "使用其他端口安装或启动，例如加上 --port %d（或设置 PAIHUO_PORT=%d）。" % (alt_port, alt_port),
                "如果你确实要替换旧服务，请先停止旧目录里的 paihuo。",
            ],
            code="port_in_use_by_other_paihuo",
            extra=extra,
        )
    who = "：%s" % holder if holder else ""
    raise CliError(
        "端口 %d 已被其他程序占用%s。" % (port, who),
        hints=[
            "换一个端口，例如加上 --port %d（或设置 PAIHUO_PORT=%d）。" % (alt_port, alt_port),
            "或先关闭占用端口 %d 的程序后重试。" % port,
        ],
        code="port_in_use",
        extra=extra,
    )


class ServiceFile(NamedTuple):
    """The service file as it is and as the next start needs it."""

    path: str
    old: Optional[bytes]  # None if there is no file yet.
    new: bytes
    replaced: Sequence[str] = ()  # Settings of the user that paihuo sets to its own.
    comments_lost: bool = False


def _unreadable_service_file(path: str, reason: str) -> CliError:
    name, kind = os.path.splitext(os.path.basename(path))
    quoted = shlex.quote(path)
    if kind == ".plist":
        check = "plutil -lint %s 会指出错误；它说没有错误时，先用 plutil -convert xml1 %s 转换格式" % (quoted, quoted)
        stop = "launchctl bootout %s/%s" % (_launchd_domain(), name)
    else:
        check = "systemd-analyze --user verify %s 会指出错误" % quoted
        stop = "systemctl --user stop %s" % name
    return CliError(
        "服务文件无法读取，没有改动它：%s" % path,
        detail=reason,
        hints=[
            "改正文件后重试：%s。" % check,
            "要停止服务，执行 %s。" % stop,
            "不需要里面的设置时：停止服务，再把文件移到别处；paihuo start 会写一份新的。",
        ],
        code="service_file_unreadable",
        extra={"service_path": path},
    )


def _unwritable_service_file(path: str, exc: OSError) -> CliError:
    return CliError(
        "服务文件无法改写或删除，没有改动它：%s" % path,
        detail=exc.strerror or type(exc).__name__,
        hints=[
            "检查磁盘空间，以及这个文件和所在目录的权限（macOS 上用 ls -lO 看它是否带 uchg 锁定标记），然后重试。",
            "或加上 --no-service，改用不需要这个文件的后台进程模式启动。",
        ],
        code="service_file_unwritable",
        extra={"service_path": path},
    )


def _read_service_file(path: str) -> Optional[bytes]:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise _unreadable_service_file(path, exc.strerror or type(exc).__name__) from None


def _service_file_target(path: str) -> str:
    """Where a new file goes: a link stays a link, unless the folder behind it is closed."""
    target = os.path.realpath(path)
    return target if os.access(os.path.dirname(target), os.W_OK) else path


def _write_service_file(path: str, content: bytes) -> None:
    """Only for its owner, as the user may have put tokens into it."""
    if _read_service_file(path) != content:
        atomic_write(_service_file_target(path), content, mode=0o600)


def _try_service_file(path: str, content: bytes) -> None:
    """Raise if _write_service_file() would fail, but change nothing."""
    target = _service_file_target(path)
    try:
        flags = getattr(os.lstat(target), "st_flags", 0) if os.path.lexists(target) else 0
        if flags & (stat.UF_IMMUTABLE | stat.SF_IMMUTABLE):  # macOS then refuses only the last step.
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        atomic_write(target + ".paihuo-try", content)
        os.unlink(target + ".paihuo-try")
    except OSError as exc:
        raise _unwritable_service_file(path, exc) from None


def _keep_replaced_file(install_dir: str, service_path: str, content: bytes) -> str:
    """Put the old service file into the folder of paihuo, only for its owner; returns the path."""
    base = os.path.join(install_dir, os.path.basename(service_path) + ".bak")
    path, number = base, 1
    while os.path.exists(path):
        with open(path, "rb") as fh:
            if fh.read() == content:
                return path
        number += 1
        path = "%s%d" % (base, number)
    atomic_write(path, content, mode=0o600)
    return path


def _kept_copies(install_dir: str) -> List[str]:
    """What _keep_replaced_file() has put there."""
    names = sorted(os.listdir(install_dir)) if os.path.isdir(install_dir) else []
    return [os.path.join(install_dir, name) for name in names if re.search(r"[.](plist|service)[.]bak[0-9]*$", name)]


def _replaced(names: Sequence[str], found: Dict[str, Any], now: Dict[str, Any], last: Dict[str, Any]) -> List[str]:
    """Those of `names` whose value in the file is neither the new one nor from the last start.

    If nobody knows the last PATH, it is one of them when folders get lost that are there.
    """
    changed = [name for name in names if name in found and found[name] not in (now.get(name), last.get(name))]
    if "PATH" in changed and last["PATH"] == "":
        lost = set(str(found["PATH"]).split(os.pathsep)) - set(now["PATH"].split(os.pathsep))
        if not any(os.path.isabs(folder) and os.path.isdir(folder) for folder in lost):
            changed.remove("PATH")
    return changed


def _put_service_file(install_dir: str, plan: ServiceFile) -> Optional[str]:
    """Write the new file; returns a note on what of the user's was not kept, without any value."""
    lost, said = [], []
    if plan.replaced:
        lost.append("以下内容由 paihuo 管理，已换成它自己的设置：%s" % "、".join(plan.replaced))
    if plan.comments_lost:
        lost.append("注释没有保留")
    if lost and plan.old is not None:
        copy = _keep_replaced_file(install_dir, plan.path, plan.old)
        said.append("%s。其他内容都保留，原文件存为 %s" % ("；".join(lost), copy))
    if plan.old != plan.new and os.path.islink(plan.path) and _service_file_target(plan.path) == plan.path:
        said.append("它原来是指向 %s 的链接，那里不能写，所以换成了普通文件" % os.path.realpath(plan.path))
    _write_service_file(plan.path, plan.new)
    if "PATH" in plan.replaced:
        said.append("要让 PATH 带上别的目录，请在 PATH 里有它们的终端运行 paihuo restart")
    if "PAIHUO_PORT" in plan.replaced:
        said.append("换端口请用 paihuo restart --port")
    return "服务文件已改写。%s。" % "。".join(said) if said else None


def _last_start(install_dir: str, python_bin: str, port: int, service_path: str) -> Tuple[str, int, str]:
    """(python, port, PATH) that the last start wrote into the service file; the rest comes from the user.

    PATH is empty if service.json does not say what it was.
    """
    written = last_written(install_dir)
    try:
        port = validate_port(written.get("port"))
    except CliError:
        pass
    path = written.get("path") or ("" if written else service_path)
    return str(written.get("python") or python_bin), port, str(path)


def _last_server(install_dir: str) -> str:
    """The server that the last start wrote into the service file."""
    return str(last_written(install_dir).get("server") or PYTHON_SERVER)


def launchd_plist_path(label: str, home: Optional[str] = None) -> str:
    return os.path.join(home or default_home(), "Library", "LaunchAgents", "%s.plist" % validate_label(label))


def launchd_settings(
    label: str,
    install_dir: str,
    python_bin: str,
    port: int,
    service_path: str,
    home: str,
    server: str = PYTHON_SERVER,
) -> Dict[str, Any]:
    """What paihuo writes into the plist: NO API key or secret values."""
    return {
        "Label": validate_label(label),
        "ProgramArguments": server_command(install_dir, python_bin, server),
        "WorkingDirectory": install_dir,
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": os.path.join(install_dir, "stdout.log"),
        "StandardErrorPath": os.path.join(install_dir, "stderr.log"),
        "EnvironmentVariables": {
            "HOME": home,
            "PATH": service_path,
            "PAIHUO_PORT": str(validate_port(port)),
        },
    }


def render_launchd_plist(
    label: str,
    install_dir: str,
    python_bin: str,
    port: int,
    service_path: str,
    home: str,
    server: str = PYTHON_SERVER,
) -> bytes:
    return _dump_plist(launchd_settings(label, install_dir, python_bin, port, service_path, home, server))


def _dump_plist(data: Dict[str, Any]) -> bytes:
    """As XML, unless a value would not survive that, such as a carriage return or a control character."""
    try:
        content = plistlib.dumps(data, sort_keys=True)
        if plistlib.loads(content) == data:
            return content
    except (TypeError, ValueError):
        pass
    return plistlib.dumps(data, fmt=plistlib.FMT_BINARY, sort_keys=True)


def parse_launchd_plist(plist_path: str, content: bytes) -> Dict[str, Any]:
    reason = ""
    text = content.lstrip()  # launchd does not mind empty lines at the beginning, but plistlib does.
    try:
        data = plistlib.loads(text)
    except Exception as exc:  # Which one depends on what is wrong. Its text may repeat a value.
        line = getattr(exc, "lineno", None)
        skipped = content[: len(content) - len(text)].count(b"\n")
        reason = "第 %d 行有语法错误" % (line + skipped) if line else "不是有效的 plist（%s）" % type(exc).__name__
    else:
        if not isinstance(data, dict) or not isinstance(data.get("EnvironmentVariables", {}), dict):
            reason = "plist 本身和其中的 EnvironmentVariables 都必须是 dict"
    if reason:
        raise _unreadable_service_file(plist_path, reason)
    return data


def merge_launchd_plist(existing: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    """The user's file with paihuo's own settings; its other ones only fill in what is missing."""
    kept = {key: value for key, value in existing.items() if key not in LAUNCHD_DROPPED_KEYS}
    own = {key: settings[key] for key in LAUNCHD_OWN_KEYS}
    variables = {**existing.get("EnvironmentVariables", {}), **settings["EnvironmentVariables"]}
    return {**settings, **kept, **own, "EnvironmentVariables": variables}


def _plan_plist(
    install_dir: str, label: str, python_bin: str, port: int, service_path: str, home: str, server: str = PYTHON_SERVER
) -> ServiceFile:
    plist_path = launchd_plist_path(label, home=home)
    check_launchd_conflict(plist_path, install_dir)
    settings = launchd_settings(label, install_dir, python_bin, port, service_path, home, server)
    content = _read_service_file(plist_path)
    if content is None:
        return ServiceFile(plist_path, None, _dump_plist(settings))
    existing = parse_launchd_plist(plist_path, content)
    merged = merge_launchd_plist(existing, settings)
    if merged == existing:
        return ServiceFile(plist_path, content, content)
    last_dir = _launchd_workdir(plist_path) or install_dir  # The same one, but maybe through a link.
    last_start = _last_start(install_dir, python_bin, port, service_path)
    last = launchd_settings(label, last_dir, *last_start, home, _last_server(install_dir))
    variables = [found.get("EnvironmentVariables", {}) for found in (existing, settings, last)]
    names = _replaced(LAUNCHD_OWN_KEYS + LAUNCHD_DROPPED_KEYS, existing, settings, last)
    names += _replaced(LAUNCHD_OWN_VARIABLES, *variables)
    comments_lost = b"<!--" in content and not content.startswith(b"bplist")  # There it is part of a value.
    return ServiceFile(plist_path, content, _dump_plist(merged), names, comments_lost)


def _launchd_workdir(plist_path: str) -> Optional[str]:
    content = _read_service_file(plist_path)
    if content is None:
        return None
    existing_dir = parse_launchd_plist(plist_path, content).get("WorkingDirectory")
    if isinstance(existing_dir, str) and existing_dir:
        return existing_dir
    return None


def _launchd_belongs_to(plist_path: str, install_dir: str) -> bool:
    existing_dir = _launchd_workdir(plist_path)
    if not existing_dir:
        return False
    return os.path.realpath(existing_dir) == os.path.realpath(install_dir)


def check_launchd_conflict(plist_path: str, install_dir: str) -> None:
    existing_dir = _launchd_workdir(plist_path)
    if existing_dir and os.path.realpath(existing_dir) != os.path.realpath(install_dir):
        raise CliError(
            "launchd 服务 %s 已指向其他目录（%s），不会覆盖它。" % (os.path.basename(plist_path), existing_dir),
            hints=[
                "换一个服务名和端口安装，例如：--label %s-2 --port %d" % (DEFAULT_MAC_LABEL, DEFAULT_PORT + 1),
                "或先手动卸载旧服务后再重试。",
            ],
            code="service_conflict",
            extra={"service_path": plist_path, "existing_dir": existing_dir},
        )


def _wait_lock_released(install_dir: str, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while is_lock_held(install_dir):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def _ask_manager(words: Sequence[str], timeout: float = MANAGER_SEC) -> "Optional[subprocess.CompletedProcess[str]]":
    """Run launchctl or systemctl; None if it is still at work after this time."""
    try:
        return subprocess.run(
            list(words), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return None


def _stop_service(
    install_dir: str, stop: Sequence[str], kill: Sequence[str], timeout: float, kill_after: Optional[float]
) -> bool:
    """Both systems wait for the end of a service, and kill one that hangs: launchd after 20 seconds, systemd after 90.

    With `kill_after` it is killed after that time, also if it has no lock yet: another server has to start.
    """
    done = _ask_manager(stop, kill_after or MANAGER_SEC)
    hangs = done is None and kill_after is not None
    released = not hangs and _wait_lock_released(install_dir, timeout=kill_after or timeout)
    if kill_after and (not released or done is None or done.returncode == LAUNCHD_STILL_ENDING):
        _ask_manager(kill)
        done = _ask_manager(stop)
        released = _wait_lock_released(install_dir, timeout=timeout)
    return released or (done is not None and done.returncode == 0)


def _launchd_domain() -> str:
    return "gui/%d" % os.getuid()


def _restore_launchd(plist_path: str, label: str, backup_bytes: Optional[bytes]) -> None:
    """Load the file of before again; if there was none, only take the new one away."""
    domain = _launchd_domain()
    try:
        if backup_bytes is None:
            if os.path.exists(plist_path):
                os.unlink(plist_path)
            return
        _write_service_file(plist_path, backup_bytes)
        for args in (["bootstrap", domain, plist_path], ["kickstart", "-k", "%s/%s" % (domain, label)]):
            subprocess.run(
                ["launchctl"] + args,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
    except (OSError, subprocess.SubprocessError):
        pass


def start_launchd(
    install_dir: str,
    label: str,
    python_bin: str,
    port: int,
    service_path: str,
    home: str,
    server: str = PYTHON_SERVER,
) -> Tuple[str, bool, Optional[bytes], Optional[str]]:
    """Install/reload launchd agent; returns (plist_path, existed_before, backup_bytes, note)."""
    plan = _plan_plist(install_dir, label, python_bin, port, service_path, home, server)
    plist_path, backup_bytes = plan.path, plan.old
    existed = backup_bytes is not None
    domain = _launchd_domain()
    service_target = "%s/%s" % (domain, label)

    subprocess.run(
        ["launchctl", "bootout", service_target],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    _wait_lock_released(install_dir, timeout=3.0)

    try:
        note = _put_service_file(install_dir, plan)
    except OSError as exc:
        _restore_launchd(plist_path, label, backup_bytes)
        raise _unwritable_service_file(plist_path, exc) from None

    boot = subprocess.run(
        ["launchctl", "bootstrap", domain, plist_path],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if boot.returncode != 0:
        _restore_launchd(plist_path, label, backup_bytes)
        detail = (boot.stderr or boot.stdout).strip()
        raise CliError(
            "无法向 macOS launchd 注册服务（%s）。" % label,
            detail=detail,
            hints=[
                "如果你正在无图形界面的 SSH 会话中操作，请改用 --no-service 后台进程模式启动。",
                "若在桌面终端运行，可检查 ~/Library/LaunchAgents 目录权限后重试。",
            ],
            code="service_register_failed",
            extra={"existed": True} if existed else None,
        )

    subprocess.run(
        ["launchctl", "kickstart", "-k", service_target],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return plist_path, existed, backup_bytes, note


def stop_launchd(
    install_dir: str,
    label: str,
    timeout: float = STOP_TIMEOUT_SEC,
    home: Optional[str] = None,
    kill_after: Optional[float] = None,
) -> bool:
    plist_path = launchd_plist_path(label, home=home)
    if not _launchd_belongs_to(plist_path, install_dir):
        return False
    service_target = "%s/%s" % (_launchd_domain(), validate_label(label))
    stop, kill = ["launchctl", "bootout", service_target], ["launchctl", "kill", "SIGKILL", service_target]
    return _stop_service(install_dir, stop, kill, timeout, kill_after)


def rollback_launchd(
    install_dir: str,
    label: str,
    plist_path: str,
    existed_before: bool,
    backup_bytes: Optional[bytes] = None,
    home: Optional[str] = None,
) -> None:
    resolved_home = home or os.path.dirname(os.path.dirname(os.path.dirname(plist_path)))
    try:
        stop_launchd(install_dir, label, timeout=3.0, home=resolved_home)
    except (OSError, subprocess.SubprocessError):
        pass
    if backup_bytes is not None or not existed_before:
        _restore_launchd(plist_path, validate_label(label), backup_bytes)


def remove_launchd(install_dir: str, label: str, home: Optional[str] = None) -> bool:
    plist_path = launchd_plist_path(label, home=home)
    if not _launchd_belongs_to(plist_path, install_dir):
        return False
    stop_launchd(install_dir, label, home=home)
    try:
        os.unlink(plist_path)
    except OSError as exc:
        raise _unwritable_service_file(plist_path, exc) from None
    return True


def systemd_unit_path(label: str, home: Optional[str] = None) -> str:
    return os.path.join(home or default_home(), ".config", "systemd", "user", "%s.service" % validate_label(label))


def _systemd_escape_specifier(value: str) -> str:
    return value.replace("%", "%%")


def _systemd_quote(value: str) -> str:
    escaped = _systemd_escape_specifier(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"%s"' % escaped


def render_systemd_unit(
    label: str,
    install_dir: str,
    python_bin: str,
    port: int,
    service_path: str,
    server: str = PYTHON_SERVER,
) -> str:
    """Build systemd user unit text with NO API key or secret values."""
    exec_start = " ".join(map(_systemd_quote, server_command(install_dir, python_bin, server)))
    return (
        "[Unit]\n"
        "Description=paihuo (%s)\n"
        "\n"
        "[Service]\n"
        "ExecStart=%s\n"
        "WorkingDirectory=%s\n"
        "Environment=%s\n"
        "Environment=%s\n"
        "Restart=always\n"
        "RestartSec=5\n"
        "KillMode=mixed\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
        % (
            validate_label(label),
            exec_start,
            _systemd_escape_specifier(install_dir),
            _systemd_quote("PATH=" + service_path),
            _systemd_quote("PAIHUO_PORT=%d" % validate_port(port)),
        )
    )


class UnitLine(NamedTuple):
    section: str
    key: str  # Empty for a comment, a header and an empty line.
    value: str
    text: str  # As it stands in the file, with all the lines that it goes on in.


def _unit_lines(text: str) -> List[UnitLine]:
    """As systemd reads it: a line that ends with a backslash goes on in the next one, past any comment."""
    rows: List[UnitLine] = []
    section = joined = raw = ""
    for line in re.findall(r"[^\n]*\n|[^\n]+$", text) + [""]:
        if not line and not raw:
            break
        raw += line if line.endswith("\n") else line + "\n"  # Also ends a last line that goes on.
        body = line.rstrip("\r\n")
        comment = body.lstrip(" \t").startswith(("#", ";"))
        if comment and joined:
            continue
        if not comment and (len(body) - len(body.rstrip("\\"))) % 2:
            joined += body[:-1] + " "
            continue
        joined = "" if comment else (joined + body).strip(" \t\ufeff")
        key, equals, value = joined.partition("=")
        if joined.startswith("[") and joined.endswith("]"):
            section, equals = joined[1:-1], ""
        rows.append(UnitLine(section, key.rstrip(" \t") if equals else "", value.lstrip(" \t"), raw))
        joined = raw = ""
    return rows


def parse_systemd_unit(unit_path: str, content: bytes) -> List[UnitLine]:
    rows = _unit_lines(content.decode("utf-8", "surrogateescape"))
    if not any(row.section == "Service" for row in rows):
        raise _unreadable_service_file(unit_path, "没有 [Service] 段")
    return rows


def _unit_variables(value: str) -> List[Tuple[str, str]]:
    """(name, the word as it is written) of an Environment= line; nothing if a quote is not closed."""
    found: List[Tuple[str, str]] = []
    at = 0
    while at < len(value):
        word = UNIT_WORD_RE.match(value, at)
        if not word:
            return []
        if word.group().strip(" \t"):
            found.append((word.group().lstrip("\"'").partition("=")[0], word.group()))
        at = word.end()
    return found


def _without_own_variables(row: UnitLine) -> str:
    found = _unit_variables(row.value)
    kept = [word for name, word in found if name not in SYSTEMD_OWN_VARIABLES]
    if len(kept) == len(found):
        return row.text
    return "Environment=%s\n" % " ".join(kept) if kept else ""


def merge_systemd_unit(existing: Sequence[UnitLine], settings: Sequence[UnitLine]) -> str:
    """The user's file with paihuo's own settings; its other ones only fill in what is missing."""
    last = {(row.section, row.key): number for number, row in enumerate(existing)}
    texts: List[str] = []
    for number, row in enumerate(existing):
        place = (row.section, row.key)
        text = row.text
        if place in SYSTEMD_OWN_KEYS:
            text = _without_own_variables(row) if row.key == "Environment" else ""
            if number == last[place]:  # The last value wins, so paihuo's come after all others.
                text += "".join(one.text for one in settings if (one.section, one.key) == place)
        texts.append(text)
    for section in ("Unit", "Service", "Install"):
        missing = "".join(
            one.text for one in settings if one.key and one.section == section and (section, one.key) not in last
        )
        ends = [number for number, row in enumerate(existing) if row.section == section and row.text.strip()]
        if missing and ends:
            texts[ends[-1]] += missing
        elif missing:
            texts.append("\n[%s]\n%s" % (section, missing))
    return "".join(texts)


def _expand_specifiers(value: str) -> str:
    known = {"%%": "%", "%h": default_home()}
    return re.sub("%.", lambda match: known.get(match.group(), match.group()), value)


def _unit_own_values(rows: Sequence[UnitLine]) -> Dict[str, Any]:
    """The values of what paihuo sets, as they are written but without quotes; the last one counts."""
    service = [row for row in rows if row.section == "Service"]
    starts = [row.value for row in service if row.key == "ExecStart"]
    words = [pair for row in service if row.key == "Environment" for pair in _unit_variables(row.value)]
    own = {name: re.sub("[\"']", "", word) for name, word in words if name in SYSTEMD_OWN_VARIABLES}
    found = {name: _expand_specifiers(word.partition("=")[2]) for name, word in own.items()}
    return dict(found, ExecStart=starts) if starts else found


def _plan_unit(
    install_dir: str, label: str, python_bin: str, port: int, service_path: str, home: str, server: str = PYTHON_SERVER
) -> ServiceFile:
    unit_path = systemd_unit_path(label, home=home)
    check_systemd_conflict(unit_path, install_dir)
    settings = render_systemd_unit(label, install_dir, python_bin, port, service_path, server)
    content = _read_service_file(unit_path)
    if content is None:
        return ServiceFile(unit_path, None, settings.encode("utf-8", "surrogateescape"))
    existing = parse_systemd_unit(unit_path, content)
    fresh = _unit_lines(settings)
    merged = merge_systemd_unit(existing, fresh)
    last_dir = _systemd_workdir(unit_path) or install_dir  # The same one, but maybe through a link.
    last_start = _last_start(install_dir, python_bin, port, service_path)
    last = render_systemd_unit(label, last_dir, *last_start, _last_server(install_dir))
    values = [_unit_own_values(rows) for rows in (existing, fresh, _unit_lines(last))]
    names = _replaced(("ExecStart",) + SYSTEMD_OWN_VARIABLES, *values)
    comments = re.findall(r"^[ \t]*[#;].*$", "".join(row.text for row in existing), re.M)
    lost = any(comment not in merged for comment in comments)  # One in the middle of a line that goes on.
    return ServiceFile(unit_path, content, merged.encode("utf-8", "surrogateescape"), names, comments_lost=lost)


def _systemd_workdir(unit_path: str) -> Optional[str]:
    content = _read_service_file(unit_path)
    if content is None:
        return None
    found = None
    for row in parse_systemd_unit(unit_path, content):
        if (row.section, row.key) == ("Service", "WorkingDirectory") and row.value:
            found = row.value
    if not found:
        return None
    if len(found) >= 2 and found[0] == '"' and found[-1] == '"':
        found = found[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return _expand_specifiers(found)


def _systemd_belongs_to(unit_path: str, install_dir: str) -> bool:
    existing_dir = _systemd_workdir(unit_path)
    if not existing_dir:
        return False
    return os.path.realpath(existing_dir) == os.path.realpath(install_dir)


def check_systemd_conflict(unit_path: str, install_dir: str) -> None:
    existing_dir = _systemd_workdir(unit_path)
    if existing_dir and os.path.realpath(existing_dir) != os.path.realpath(install_dir):
        # The name may not be UTF-8, but what is printed must be.
        existing_dir = existing_dir.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        raise CliError(
            "systemd 服务 %s 已指向其他目录（%s），不会覆盖它。" % (os.path.basename(unit_path), existing_dir),
            hints=[
                "换一个服务名和端口安装，例如：--label %s-2 --port %d" % (DEFAULT_LINUX_SERVICE, DEFAULT_PORT + 1),
                "或先手动停用旧服务后再重试。",
            ],
            code="service_conflict",
            extra={"service_path": unit_path, "existing_dir": existing_dir},
        )


def _systemd_journal_tail(label: str, limit: int = 20, since: Optional[float] = None) -> List[str]:
    """The last lines of the journal. With `since`, to explain a start that has failed: what the service itself has
    said from then on, as it stands in a stderr.log, or what systemd says of it if that is nothing."""
    journal = shutil.which("journalctl")
    if not journal:
        return []
    unit = "%s.service" % validate_label(label)
    questions = [["-u", unit]]
    if since is not None:
        begin = ["--since", "@%d" % since]
        questions = [["_SYSTEMD_USER_UNIT=" + unit, "-o", "cat"] + begin, ["-u", unit] + begin]
    for question in questions:
        try:
            done = subprocess.run(
                [journal, "--user", "-n", str(limit), "--no-pager"] + question,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        if lines:
            return lines[-limit:]
    return []


def _restore_systemd_unit(unit_path: str, label: str, existed: bool, backup_bytes: Optional[bytes]) -> None:
    unit_name = "%s.service" % validate_label(label)
    if existed and backup_bytes is not None:
        try:
            _write_service_file(unit_path, backup_bytes)
            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
            subprocess.run(
                ["systemctl", "--user", "enable", unit_name],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
            subprocess.run(
                ["systemctl", "--user", "restart", unit_name],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    elif not existed and os.path.exists(unit_path):
        try:
            os.unlink(unit_path)
            subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass


def start_systemd(
    install_dir: str,
    label: str,
    python_bin: str,
    port: int,
    service_path: str,
    home: str,
    server: str = PYTHON_SERVER,
) -> Tuple[str, bool, Optional[bytes], Optional[str]]:
    """Install/reload the systemd user unit; returns (unit_path, existed_before, backup_bytes, note)."""
    plan = _plan_unit(install_dir, label, python_bin, port, service_path, home, server)
    unit_path, backup_bytes = plan.path, plan.old
    existed = backup_bytes is not None
    try:
        note = _put_service_file(install_dir, plan)
    except OSError as exc:
        _restore_systemd_unit(unit_path, label, existed, backup_bytes)
        raise _unwritable_service_file(unit_path, exc) from None

    reload_res = subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if reload_res.returncode != 0:
        _restore_systemd_unit(unit_path, label, existed, backup_bytes)
        raise CliError(
            "systemctl --user daemon-reload 执行失败。",
            detail=(reload_res.stderr or reload_res.stdout).strip(),
            hints=["可以加上 --no-service 改用普通后台进程模式启动。"],
            code="service_register_failed",
            extra={"existed": True} if existed else None,
        )

    enable_res = subprocess.run(
        ["systemctl", "--user", "enable", "--now", "%s.service" % validate_label(label)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if enable_res.returncode != 0:
        _restore_systemd_unit(unit_path, label, existed, backup_bytes)
        raise CliError(
            "无法启动 systemd 用户服务（%s）。" % label,
            detail=(enable_res.stderr or enable_res.stdout).strip(),
            hints=["可以加上 --no-service 改用普通后台进程模式启动。"],
            code="service_register_failed",
            extra={"existed": True} if existed else None,
        )
    return unit_path, existed, backup_bytes, note


def stop_systemd(
    install_dir: str,
    label: str,
    timeout: float = STOP_TIMEOUT_SEC,
    home: Optional[str] = None,
    kill_after: Optional[float] = None,
) -> bool:
    unit_path = systemd_unit_path(label, home=home)
    if not _systemd_belongs_to(unit_path, install_dir):
        return False
    unit, ask = "%s.service" % validate_label(label), ["systemctl", "--user"]
    return _stop_service(install_dir, ask + ["stop", unit], ask + ["kill", "-s", "KILL", unit], timeout, kill_after)


def rollback_systemd(
    install_dir: str,
    label: str,
    unit_path: str,
    existed_before: bool,
    backup_bytes: Optional[bytes] = None,
) -> List[str]:
    journal = _systemd_journal_tail(label)
    try:
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", "%s.service" % validate_label(label)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
        _wait_lock_released(install_dir, timeout=3.0)
    except (OSError, subprocess.SubprocessError):
        pass
    _restore_systemd_unit(unit_path, label, existed_before, backup_bytes)
    return journal


def remove_systemd(install_dir: str, label: str, home: Optional[str] = None) -> bool:
    unit_path = systemd_unit_path(label, home=home)
    if not _systemd_belongs_to(unit_path, install_dir):
        return False
    unit_name = "%s.service" % validate_label(label)
    subprocess.run(
        ["systemctl", "--user", "disable", "--now", unit_name],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    _wait_lock_released(install_dir, timeout=STOP_TIMEOUT_SEC)
    try:
        os.unlink(unit_path)
    except OSError as exc:
        raise _unwritable_service_file(unit_path, exc) from None
    subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return True


def read_pid_file(install_dir: str) -> Optional[int]:
    path = pid_file_path(install_dir)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read().strip()
        return int(text) if text and text.isascii() and text.isdigit() and int(text) > 1 else None
    except OSError:
        return None


def _process_cmdline(pid: int) -> str:
    proc_cmdline = "/proc/%d/cmdline" % pid
    if os.path.isfile(proc_cmdline):
        try:
            with open(proc_cmdline, "rb") as fh:
                data = fh.read().decode("utf-8", "replace")
            return data.replace("\x00", " ").strip()
        except OSError:
            return ""
    ps_bin = shutil.which("ps")
    if ps_bin:
        try:
            done = subprocess.run(
                [ps_bin, "-p", str(pid), "-o", "command="],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=3,
            )
            if done.returncode == 0:
                return done.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def pid_looks_like_paihuo(pid: int, install_dir: str) -> bool:
    cmdline = _process_cmdline(pid)
    if not cmdline:
        return False
    expected = os.path.join(install_dir, "paihuo.py")
    real_expected = os.path.realpath(expected)
    return expected in cmdline or real_expected in cmdline


@contextlib.contextmanager
def _in_one_piece() -> Iterator[None]:
    """Ctrl-C waits until the end of this. Between the start of a process and its pid file it would leave one behind
    that no command finds."""
    came: List[Tuple[int, Any]] = []
    usual = {number: signal.getsignal(number) for number in BREAKS}
    handlers = {number: handler for number, handler in usual.items() if callable(handler)}
    for number in handlers:
        signal.signal(number, lambda *args: came.append(args))
    try:
        yield
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)
        for number, frame in came[:1]:
            handlers[number](number, frame)


def start_background(
    install_dir: str,
    python_bin: str,
    port: int,
    service_path: str,
    server: str = PYTHON_SERVER,
) -> subprocess.Popen:
    stdout_path = os.path.join(install_dir, "stdout.log")
    stderr_path = os.path.join(install_dir, "stderr.log")
    env = server_environment(server)
    env["PATH"] = service_path
    env["PAIHUO_PORT"] = str(validate_port(port))
    with open_private(stdout_path, os.O_APPEND) as out_fh, open_private(stderr_path, os.O_APPEND) as err_fh:
        with _in_one_piece():
            proc = subprocess.Popen(
                server_command(install_dir, python_bin, server),
                cwd=install_dir,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_fh,
                stderr=err_fh,
                start_new_session=True,
            )
            try:
                atomic_write(pid_file_path(install_dir), "%d\n" % proc.pid, mode=0o600)
            except OSError:
                # On a full disk the Python version may go on without it. The new one would keep that from starting.
                if server == NEW_SERVER:
                    stop_background(install_dir, timeout=3.0, proc=proc)
                raise
    return proc


def _wait_ended(install_dir: str, pid: int, timeout: float) -> bool:
    """Wait for the end of a server that may not have its lock yet."""
    deadline = time.monotonic() + timeout
    while is_lock_held(install_dir) or pid_looks_like_paihuo(pid, install_dir):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def stop_background(
    install_dir: str,
    timeout: float = STOP_TIMEOUT_SEC,
    proc: Optional[subprocess.Popen] = None,
    kill_after: Optional[float] = None,
) -> bool:
    """`kill_after` is as in _stop_service(); without it, a server that hangs goes on."""
    stopped = False
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            stopped = True
        except (ProcessLookupError, OSError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except (ProcessLookupError, OSError, subprocess.TimeoutExpired):
                pass
    else:
        pid = read_pid_file(install_dir)
        if pid is not None and pid_looks_like_paihuo(pid, install_dir):
            for signum in (signal.SIGTERM, signal.SIGKILL) if kill_after else (signal.SIGTERM,):
                try:
                    os.kill(pid, signum)
                    stopped = True
                except ProcessLookupError:
                    stopped = True
                except OSError:
                    pass
                patience = kill_after if kill_after and signum == signal.SIGTERM else timeout
                if _wait_ended(install_dir, pid, patience):
                    break
            timeout = 0  # That was long enough.
    released = _wait_lock_released(install_dir, timeout=timeout)
    if not is_lock_held(install_dir):
        try:
            os.unlink(pid_file_path(install_dir))
        except OSError:
            pass
    return released or stopped


def _ask_targets(port: int, api_key: str) -> Tuple[Optional[int], object]:
    """Query /targets. It waits a minute for a Vibe Island that is silent; /mcp then checks the key."""
    status, targets = http_get_json(port, "/targets", key=api_key, timeout=2.0)
    if status is None:
        status, _ = http_get_json(port, "/mcp", key=api_key, timeout=2.0)
        if status == 405:  # The answer to every GET with the right key.
            status = 200
    return status, targets


def _probe_owned_service(install_dir: str, port: int) -> Dict[str, object]:
    lock_held = is_lock_held(install_dir)
    status, health = http_get_json(port, "/health", timeout=HEALTH_REPLY_SEC)
    health_ok = status == 200 and isinstance(health, dict) and health.get("status") == "ok"
    auth_status: Optional[int] = None
    targets: object = None
    key_err = ""
    if health_ok:
        try:
            api_key = read_api_key(install_dir)
            auth_status, targets = _ask_targets(port, api_key)
        except CliError as exc:
            key_err = exc.message
    owned = bool(lock_held and health_ok and auth_status == 200)
    return {
        "lock_held": lock_held,
        "health_status": status,
        "health": health if isinstance(health, dict) else None,
        "health_ok": health_ok,
        "auth_status": auth_status,
        "targets": targets if isinstance(targets, dict) else None,
        "target_ids": extract_target_ids(targets),
        "targets_by_tier": extract_targets_by_tier(targets),
        "experimental_errors": extract_experimental_errors(targets),
        "key_error": key_err,
        "owned": owned,
    }


def wait_until_healthy(
    install_dir: str,
    port: int,
    proc: Optional[subprocess.Popen] = None,
    timeout: float = HEALTH_TIMEOUT_SEC,
    extra_log_fn=None,
    log_begin: int = 0,
) -> Tuple[Dict[str, object], Dict[str, object]]:
    deadline = time.monotonic() + timeout
    last_auth_status: Optional[int] = None
    while True:
        if proc is not None and proc.poll() is not None:
            reason, hints, tail = diagnose_stderr(install_dir, port, log_begin=log_begin)
            raise CliError(reason, hints=hints, detail=end_of_log(tail), code="health_failed")

        req_timeout = min(HEALTH_REPLY_SEC, max(0.5, deadline - time.monotonic()))
        status, health = http_get_json(port, "/health", timeout=req_timeout)
        if status == 200 and isinstance(health, dict) and health.get("status") == "ok":
            if not is_lock_held(install_dir):
                alt_port = port + 1 if port < 65535 else port - 1
                raise CliError(
                    "端口 %d 返回了健康响应，但锁文件未被当前目录持有（可能是另一份 paihuo 占用了该端口）。" % port,
                    hints=["请换用其他端口，例如 --port %d。" % alt_port],
                    code="port_in_use_by_other_paihuo",
                    extra={"port": port, "suggested_port": alt_port},
                )
            api_key = read_api_key(install_dir)
            auth_status, targets = _ask_targets(port, api_key)
            last_auth_status = auth_status
            if auth_status == 200:
                return health, targets if isinstance(targets, dict) else {}
            if auth_status == 401:
                alt_port = port + 1 if port < 65535 else port - 1
                raise CliError(
                    "端口 %d 上的服务与当前目录密钥不匹配（不是当前安装的 paihuo）。" % port,
                    hints=["请换用其他端口，例如 --port %d。" % alt_port],
                    code="auth_mismatch",
                    extra={"port": port, "suggested_port": alt_port},
                )

        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)

    extra = extra_log_fn() if extra_log_fn else None
    reason, hints, tail = diagnose_stderr(install_dir, port, extra_lines=extra, log_begin=log_begin)
    if last_auth_status is not None and last_auth_status != 200:
        reason = "服务已启动，但鉴权接口 /targets 返回异常状态码 %d。" % last_auth_status
    raise CliError(reason, hints=hints, detail=end_of_log(tail), code="health_failed")


def _island_note(health: Dict[str, object]) -> str:
    if health.get("island") == "not_running":
        return "（Vibe Island 没有打开，打开它就能用；其他目标不受影响）"
    if health.get("island") == "error":
        return "（Vibe Island 响应异常，不影响本地目标）"
    return ""


def _format_target_summary(health: Dict[str, object]) -> str:
    targets = health.get("targets")
    if not isinstance(targets, dict):
        return "未知"
    parts: List[str] = []
    labels = (
        ("island", "Island"),
        ("acp", "ACP"),
        ("cli", "CLI"),
        ("a2a", "A2A"),
        ("plugins", "插件"),
        ("grokbot", "GrokBot(实验)"),
        ("gemini", "GeminiWeb(实验)"),
        ("doubao", "Doubao(实验)"),
        ("nodes", "远端节点"),
    )
    for key, label in labels:
        val = targets.get(key)
        if isinstance(val, int) and val > 0:
            parts.append("%s:%d" % (label, val))
    island_state = health.get("island")
    if not parts and island_state == "not_running":
        return "暂无可用目标（Vibe Island 没有打开，打开它就能用）"
    if not parts and island_state == "error":
        return "暂无可用目标（Vibe Island 响应异常）"
    if not parts:
        return "暂无可用目标（可先运行 paihuo init --refresh 或配置目标文件）"
    summary = "、".join(parts)
    if island_state == "missing":
        summary += "（未安装 Vibe Island，已自动跳过）"
    return summary + _island_note(health)


def _start_and_verify(
    install_dir: str,
    port: int,
    label: str,
    python_bin: str,
    bin_path: Optional[str],
    no_service: bool = False,
    service_path: Optional[str] = None,
) -> Tuple[str, Optional[str], Optional[str], Dict[str, object], List[str]]:
    """Start the chosen server, or the Python version if that one cannot start; server_fields() then says so.

    Returns (mode, fallback note, note about the service file, health, target ids).
    """
    settings = (install_dir, port, label, python_bin, bin_path, no_service)
    chosen = chosen_server(install_dir)
    server, problem = usable_server(install_dir)
    if server == NEW_SERVER:
        try:
            return start_server(*settings, server=server, chosen=chosen, service_path=service_path)
        except (CliError, OSError, subprocess.SubprocessError) as exc:
            problem = why_not_started(exc)  # If it has nothing to do with the server, Python meets it too.
        # The system has got back what it had before, and that may be the same server.
        mode = choose_service_mode(no_service=no_service)[0]
        _stop_current(install_dir, explicit_label=label, mode=mode, kill_after=SICK_SERVER_SEC)
    return start_server(*settings, chosen=chosen, fallback=problem, service_path=service_path)


def why_not_started(exc: Exception) -> str:
    """In one line: what is known about it, and what the server has said last."""
    if not isinstance(exc, CliError):
        return str(exc) or type(exc).__name__
    return "：".join(filter(None, (exc.message.rstrip("。"), reason_in(exc.detail.splitlines()))))


def start_server(
    install_dir: str,
    port: int,
    label: str,
    python_bin: str,
    bin_path: Optional[str],
    no_service: bool = False,
    server: str = PYTHON_SERVER,
    chosen: str = PYTHON_SERVER,
    fallback: str = "",
    service_path: Optional[str] = None,
) -> Tuple[str, Optional[str], Optional[str], Dict[str, object], List[str]]:
    """Start this server, and take back what was changed if it does not answer. Returns what _start_and_verify() does.

    `chosen` and `fallback` go into service.json: what the user wants, and why it is not that one.
    """
    mode, fallback_note = choose_service_mode(no_service=no_service)
    service_note: Optional[str] = None
    home = default_home()
    if service_path is None:
        service_path = build_service_path(home=home)
    check_port_available_for_start(install_dir, port)
    targets_payload: Dict[str, object] = {}
    # What the server before this one has said explains nothing, and it may have been the other one.
    log = os.path.join(install_dir, "stderr.log")
    since, log_begin = time.time(), os.path.getsize(log) if os.path.isfile(log) else 0

    if mode == "launchd":
        try:
            plist_path, existed, backup_bytes, service_note = start_launchd(
                install_dir, label, python_bin, port, service_path, home, server
            )
        except CliError as exc:
            if exc.code != "service_register_failed" or (exc.extra or {}).get("existed"):
                raise
            mode = "background"
            fallback_note = "macOS launchd 注册受限，已自动改用后台进程启动（重启电脑后运行 paihuo start 即可）。"
        else:
            try:
                health, targets_payload = wait_until_healthy(install_dir, port, log_begin=log_begin)
            except Exception:
                rollback_launchd(install_dir, label, plist_path, existed, backup_bytes=backup_bytes, home=home)
                raise
    elif mode == "systemd":
        try:
            unit_path, existed, backup_bytes, service_note = start_systemd(
                install_dir, label, python_bin, port, service_path, home, server
            )
        except CliError as exc:
            if exc.code != "service_register_failed" or (exc.extra or {}).get("existed"):
                raise
            mode = "background"
            fallback_note = "systemd 用户服务注册失败，已自动改用后台进程启动（重启电脑后运行 paihuo start 即可）。"
        else:
            try:
                health, targets_payload = wait_until_healthy(
                    install_dir,
                    port,
                    extra_log_fn=lambda: _systemd_journal_tail(label, since=since),
                    log_begin=log_begin,
                )
            except Exception:
                rollback_systemd(install_dir, label, unit_path, existed, backup_bytes=backup_bytes)
                raise

    if mode == "background":
        proc = start_background(install_dir, python_bin, port, service_path, server)
        try:
            health, targets_payload = wait_until_healthy(install_dir, port, proc=proc, log_begin=log_begin)
        except Exception:
            stop_background(install_dir, timeout=3.0, proc=proc)
            raise

    write_service_meta(
        install_dir,
        {
            "port": port,
            "mode": mode,
            "python": python_bin,
            "label": label,
            "bin_path": bin_path,
            "written": last_written(install_dir)
            if mode == "background"
            else {"python": python_bin, "port": port, "path": service_path, **_noted(server)},
            **_noted(chosen),
            "fallback": fallback or None,
        },
    )
    return mode, fallback_note, service_note, health, extract_target_ids(targets_payload)


def _noted(server: str) -> Dict[str, object]:
    """As service.json has it. It says nothing of the Python version, so for most people nothing changes there."""
    return {} if server == PYTHON_SERVER else {"server": server}


def _check_service_file(
    install_dir: str,
    label: str,
    python_bin: str,
    port: int,
    no_service: bool,
    server: Optional[str] = None,
    service_path: Optional[str] = None,
) -> None:
    """Refuse what start_launchd or start_systemd would refuse, while the old service still runs."""
    mode, _ = choose_service_mode(no_service=no_service)
    if mode == "background":
        return
    home = default_home()
    make_plan = _plan_plist if mode == "launchd" else _plan_unit
    service_path = service_path or build_service_path(home=home)
    plan = make_plan(install_dir, label, python_bin, port, service_path, home, server or usable_server(install_dir)[0])
    if plan.new != plan.old:
        _try_service_file(plan.path, plan.new)


def _stop_current(
    install_dir: str,
    explicit_label: Optional[str] = None,
    mode: Optional[str] = None,
    kill_after: Optional[float] = None,
) -> List[str]:
    """`mode` is that of the last start, unless somebody knows better; `kill_after` is as in _stop_service()."""
    meta = read_service_meta(install_dir)
    label = effective_label(install_dir, explicit_label=explicit_label)
    mode = mode or str(meta.get("mode") or "")
    stopped_notes: List[str] = []

    try:
        if mode == "launchd" or (not mode and platform.system() == "Darwin" and shutil.which("launchctl")):
            if _launchd_belongs_to(launchd_plist_path(label), install_dir):
                stop_launchd(install_dir, label, kill_after=kill_after)
                stopped_notes.append("launchd")
        elif mode == "systemd" or (not mode and platform.system() == "Linux" and shutil.which("systemctl")):
            if _systemd_belongs_to(systemd_unit_path(label), install_dir):
                stop_systemd(install_dir, label, kill_after=kill_after)
                stopped_notes.append("systemd")
    except CliError:  # The file cannot be read, so nobody knows whose service it is.
        if is_lock_held(install_dir):
            raise

    if is_lock_held(install_dir) or os.path.isfile(pid_file_path(install_dir)):
        stop_background(install_dir, kill_after=kill_after)
        stopped_notes.append("background")

    return stopped_notes


def _mode_label(mode: str) -> str:
    return {
        "launchd": "macOS launchd（登录自启）",
        "systemd": "Linux systemd 用户服务（登录自启）",
        "background": "后台进程（重启后需执行 paihuo start）",
    }.get(mode, mode or "未知")


def _require_paihuo_py(install_dir: str) -> None:
    paihuo_py = os.path.join(install_dir, "paihuo.py")
    if not os.path.isfile(paihuo_py):
        raise CliError(
            "目录 %s 中找不到 paihuo.py。" % install_dir,
            hints=["请先运行 install.sh 安装，或使用 --dir 指定正确的 paihuo 目录。"],
            code="missing_paihuo",
        )


def _format_target_ids_line(target_ids: Sequence[str], health: Dict[str, object]) -> str:
    if target_ids:
        shown = "、".join(target_ids[:12])
        if len(target_ids) > 12:
            shown += " 等 %d 个" % len(target_ids)
        return shown + _island_note(health)
    return _format_target_summary(health)


@contextlib.contextmanager
def only_one_switch(install_dir: str, switching: bool = False) -> Iterator[None]:
    """A switch between the servers needs the folder for itself: it moves app/, and ends and starts the service.

    All other commands that start or stop may do so at the same time, as ever, but not while somebody switches.
    """
    try:
        fd = os.open(install_dir, os.O_RDONLY)
    except OSError:  # There is no folder yet.
        yield
        return
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if switching else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            who = "另一个 paihuo 命令正在启动、停止或更换服务" if switching else "paihuo server 正在换服务"
            hints = ["等它做完，再试一次。"]
            raise CliError("%s，这里什么都没有改动。" % who, hints, code="switch_running") from None
        except OSError:
            pass  # Some file systems have no lock for a folder.
        yield
    finally:
        os.close(fd)


def _not_during_a_switch(command: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    @functools.wraps(command)
    def run(args: argparse.Namespace) -> int:
        with only_one_switch(resolve_dir(args.dir)):
            return command(args)

    return run


@_not_during_a_switch
def cmd_setup(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    port = effective_port(install_dir, args.port)
    label = effective_label(install_dir, explicit_label=args.label)
    bin_dir = os.path.abspath(os.path.expanduser(args.bin_dir)) if args.bin_dir else default_bin_dir()
    python_bin = default_python_bin()

    # Pre-flight checks BEFORE touching wrapper, shell rc, configs, or stopping a running service.
    running_here = is_lock_held(install_dir)
    if not args.no_start:
        if not running_here:
            check_port_available_for_start(install_dir, port)
        else:
            prev_port = read_service_meta(install_dir).get("port")
            if prev_port is not None and prev_port != port:
                check_port_available_for_start(install_dir, port, allow_owned=False)
        _check_service_file(install_dir, label, python_bin, port, args.no_service)

    say("[1/4] 准备命令行入口 ...")
    wrapper_path = install_cli_wrapper(install_dir, bin_dir, python_bin)
    path_info = ensure_bin_in_shell_rc(bin_dir, no_edit=args.no_path_edit)
    say("  [OK] 命令已安装到 %s" % wrapper_path)

    say("[2/4] 初始化配置并检测本机工具 ...")
    init_info = init_config(install_dir, python_bin=python_bin, refresh=args.refresh_targets)
    tools = init_info["tools"]
    cli_names = [str(c["name"]) for c in tools["clis"]]  # type: ignore[index]
    key_path = os.path.join(install_dir, "api-key.txt")
    say("  [OK] 密钥文件：%s（仅本人可读写）" % ("已新生成" if init_info["key_created"] else "已保留现有密钥"))
    if cli_names:
        say("  [OK] 检测到命令行工具：%s" % "、".join(cli_names))
    else:
        say("  [!] 未检测到 claude/codex/codebuddy/dsh/grok/opencode，已配置 mock 目标用于自检")

    if args.no_start:
        planned_mode, planned_fallback = ("background", None) if args.no_service else choose_service_mode()
        write_service_meta(
            install_dir,
            {
                "port": port,
                "mode": planned_mode,
                "python": python_bin,
                "label": label,
                "bin_path": wrapper_path,
                "written": last_written(install_dir),
                **_noted(chosen_server(install_dir)),
                **{name: read_service_meta(install_dir).get(name) for name in ("fallback", "switching")},
            },
        )
        if JSON_MODE:
            emit_json(
                {
                    "ok": True,
                    "command": "setup",
                    "status": "initialized",
                    "install_dir": install_dir,
                    "bin_path": wrapper_path,
                    "in_path": bool(path_info.get("in_path")),
                    "rc_file": path_info.get("rc_file"),
                    "rc_updated": bool(path_info.get("updated")),
                    "port": port,
                    "http_url": "http://127.0.0.1:%d" % port,
                    "mcp_url": "http://127.0.0.1:%d/mcp" % port,
                    "key_path": key_path,
                    "key_created": bool(init_info["key_created"]),
                    "service_mode": planned_mode,
                    "service_fallback": planned_fallback,
                    "service_note": None,
                    "detected_clis": cli_names,
                    "target_ids": [],
                }
            )
            return 0
        say("[3/4] 已按 --no-start 跳过启动服务。")
        say("[4/4] 已跳过健康检查。")
        say("")
        say("安装与初始化已完成。之后运行 %s start 即可启动服务。" % (wrapper_path if not path_info.get("in_path") else "paihuo"))
        _print_path_hint(path_info)
        return 0

    say("[3/4] 启动 paihuo 服务（端口 %d）..." % port)
    if running_here:
        say("  [OK] 检测到当前目录的服务正在运行，正在重启以应用最新文件...")
        _stop_current(install_dir, explicit_label=label)
        if is_lock_held(install_dir):
            raise CliError(
                "当前目录的旧 paihuo 进程仍在运行且未能停止。",
                hints=["请先运行 paihuo stop 或检查 paihuo logs 后再重试。"],
                code="stop_failed",
            )
    mode, fallback_note, service_note, health, target_ids = _start_and_verify(
        install_dir,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=wrapper_path,
        no_service=args.no_service,
    )
    server_said = server_fields(install_dir)
    for note in filter(None, (fallback_note, service_note, server_said.get("server_note"))):
        say("  [!] %s" % note)
    say("  [OK] 服务模式：%s" % _mode_label(mode))

    say("[4/4] 验证健康与鉴权 ...")
    say("  [OK] /health 正常，密钥可用")
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "setup",
                "status": "running",
                "install_dir": install_dir,
                "bin_path": wrapper_path,
                "in_path": bool(path_info.get("in_path")),
                "rc_file": path_info.get("rc_file"),
                "rc_updated": bool(path_info.get("updated")),
                "port": port,
                "http_url": "http://127.0.0.1:%d" % port,
                "mcp_url": "http://127.0.0.1:%d/mcp" % port,
                "key_path": key_path,
                "key_created": bool(init_info["key_created"]),
                "service_mode": mode,
                "service_fallback": fallback_note,
                "service_note": service_note,
                "detected_clis": cli_names,
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": target_ids,
                "island": health.get("island"),
                **server_said,
            }
        )
        return 0
    say("")
    say("paihuo 已安装并成功启动！")
    say("  HTTP 地址：http://127.0.0.1:%d" % port)
    say("  MCP 地址： http://127.0.0.1:%d/mcp" % port)
    say("  安装目录： %s" % install_dir)
    say("  密钥文件： %s（查看请用 paihuo key）" % key_path)
    say("  已就绪目标：%s" % _format_target_ids_line(target_ids, health))
    say("")
    say("常用命令：paihuo status | paihuo doctor | paihuo logs | paihuo restart | paihuo stop | paihuo uninstall")
    _print_path_hint(path_info)
    return 0


def _print_path_hint(path_info: Dict[str, object]) -> None:
    if path_info.get("in_path"):
        return
    rc_file = path_info.get("rc_file")
    manual = path_info.get("manual_line")
    if path_info.get("updated") and rc_file:
        say("")
        say("提示：已把 paihuo 命令路径写入 %s。" % rc_file)
        say("      新开一个终端，或先执行：source %s" % shlex.quote(str(rc_file)))
    elif manual:
        say("")
        say("提示：当前 PATH 中还没有 paihuo 所在目录，如需直接输入 paihuo，请将下面这行加入你的 shell 配置：")
        say("      %s" % manual)


def cmd_init(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    info = init_config(install_dir, refresh=args.refresh)
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "init",
                "install_dir": install_dir,
                "key_path": os.path.join(install_dir, "api-key.txt"),
                "key_created": bool(info["key_created"]),
                "created_files": info["created_files"],
                "updated_files": info["updated_files"],
                "added_clis": info["added_clis"],
            }
        )
        return 0
    say("[OK] 配置初始化完成：%s" % install_dir)
    if info["key_created"]:
        say("  - 已生成密钥文件 api-key.txt（权限 600）")
    else:
        say("  - 已保留现有 api-key.txt")
    if info["created_files"]:
        say("  - 已创建：%s" % "、".join(info["created_files"]))  # type: ignore[arg-type]
    if info["updated_files"]:
        say("  - 已追加新工具到 cli-targets.json：%s" % "、".join(info["added_clis"]))  # type: ignore[arg-type]
    elif args.refresh:
        say("  - 没有发现需要追加的新命令行工具")
    return 0


@_not_during_a_switch
def cmd_start(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    port = effective_port(install_dir, args.port)
    label = effective_label(install_dir, explicit_label=args.label)
    meta = read_service_meta(install_dir)
    python_bin = str(meta.get("python") or default_python_bin())
    if not os.path.isfile(python_bin):
        python_bin = default_python_bin()
    bin_path = str(meta["bin_path"]) if isinstance(meta.get("bin_path"), str) else None

    init_config(install_dir, python_bin=python_bin)

    probe = _probe_owned_service(install_dir, port)
    if probe["owned"]:
        health = probe["health"] or {}
        if JSON_MODE:
            emit_json(
                {
                    "ok": True,
                    "command": "start",
                    "status": "running",
                    "already_running": True,
                    "install_dir": install_dir,
                    "port": port,
                    "http_url": "http://127.0.0.1:%d" % port,
                    "mcp_url": "http://127.0.0.1:%d/mcp" % port,
                    "service_mode": str(meta.get("mode") or ""),
                    "service_fallback": None,
                    "service_note": None,
                    "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                    "target_ids": probe["target_ids"],
                    "island": health.get("island"),
                    **server_fields(install_dir),
                }
            )
            return 0
        say("[OK] paihuo 已在运行中：http://127.0.0.1:%d" % port)
        server_note = server_fields(install_dir).get("server_note")
        if server_note:
            say("[!] %s" % server_note)
        return 0

    if is_lock_held(install_dir):
        old_port = meta.get("port")
        raise CliError(
            "当前目录的 paihuo 已在运行（端口 %s）。" % (old_port if old_port else "未知"),
            hints=["如需重启或更换端口，请先运行 paihuo stop，再执行 paihuo start --port %d。" % port],
            code="already_running",
            extra={"port": old_port},
        )

    _check_service_file(install_dir, label, python_bin, port, args.no_service)
    mode, fallback_note, service_note, health, target_ids = _start_and_verify(
        install_dir,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=bin_path,
        no_service=args.no_service,
    )
    server_said = server_fields(install_dir)
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "start",
                "status": "running",
                "already_running": False,
                "install_dir": install_dir,
                "port": port,
                "http_url": "http://127.0.0.1:%d" % port,
                "mcp_url": "http://127.0.0.1:%d/mcp" % port,
                "service_mode": mode,
                "service_fallback": fallback_note,
                "service_note": service_note,
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": target_ids,
                "island": health.get("island"),
                **server_said,
            }
        )
        return 0
    for note in filter(None, (fallback_note, service_note, server_said.get("server_note"))):
        say("[!] %s" % note)
    say("[OK] paihuo 已启动：http://127.0.0.1:%d（%s）" % (port, _mode_label(mode)))
    say("     已就绪目标：%s" % _format_target_ids_line(target_ids, health))
    return 0


@_not_during_a_switch
def cmd_stop(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _stop_current(install_dir, explicit_label=args.label)
    if is_lock_held(install_dir):
        raise CliError(
            "已发送停止信号，但服务进程仍未退出。",
            hints=["请稍候几秒再运行 paihuo status，或用 paihuo logs 查看日志。"],
            code="stop_failed",
        )
    if JSON_MODE:
        emit_json({"ok": True, "command": "stop", "status": "stopped", "install_dir": install_dir})
        return 0
    say("[OK] paihuo 已停止。")
    return 0


@_not_during_a_switch
def cmd_restart(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    port = effective_port(install_dir, args.port)
    label = effective_label(install_dir, explicit_label=args.label)
    meta = read_service_meta(install_dir)
    python_bin = str(meta.get("python") or default_python_bin())
    if not os.path.isfile(python_bin):
        python_bin = default_python_bin()
    bin_path = str(meta["bin_path"]) if isinstance(meta.get("bin_path"), str) else None

    init_config(install_dir, python_bin=python_bin)
    if is_lock_held(install_dir) and meta.get("port") is not None and meta.get("port") != port:
        check_port_available_for_start(install_dir, port, allow_owned=False)
    _check_service_file(install_dir, label, python_bin, port, args.no_service)
    _stop_current(install_dir, explicit_label=label)
    if is_lock_held(install_dir):
        raise CliError(
            "旧服务进程仍未退出，无法重启。",
            hints=["请运行 paihuo status 或 paihuo logs 查看原因。"],
            code="stop_failed",
        )

    mode, fallback_note, service_note, health, target_ids = _start_and_verify(
        install_dir,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=bin_path,
        no_service=args.no_service,
    )
    server_said = server_fields(install_dir)
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "restart",
                "status": "running",
                "install_dir": install_dir,
                "port": port,
                "http_url": "http://127.0.0.1:%d" % port,
                "mcp_url": "http://127.0.0.1:%d/mcp" % port,
                "service_mode": mode,
                "service_fallback": fallback_note,
                "service_note": service_note,
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": target_ids,
                "island": health.get("island"),
                **server_said,
            }
        )
        return 0
    for note in filter(None, (fallback_note, service_note, server_said.get("server_note"))):
        say("[!] %s" % note)
    say("[OK] paihuo 已重启：http://127.0.0.1:%d（%s）" % (port, _mode_label(mode)))
    say("     已就绪目标：%s" % _format_target_ids_line(target_ids, health))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    port = effective_port(install_dir, args.port)
    meta = read_service_meta(install_dir)
    mode = str(meta.get("mode") or "")
    probe = _probe_owned_service(install_dir, port)
    key_path = os.path.join(install_dir, "api-key.txt")

    if probe["owned"]:
        health = probe["health"] or {}
        exp_errors: Dict[str, str] = probe["experimental_errors"]  # type: ignore[assignment]
        server_said = server_fields(install_dir, look=True)
        if JSON_MODE:
            status_payload: Dict[str, object] = {
                "ok": True,
                "command": "status",
                "state": "running",
                "install_dir": install_dir,
                "bin_path": meta.get("bin_path"),
                "port": port,
                "http_url": "http://127.0.0.1:%d" % port,
                "mcp_url": "http://127.0.0.1:%d/mcp" % port,
                "key_path": key_path,
                "service_mode": mode,
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": probe["target_ids"],
                "targets_by_tier": probe["targets_by_tier"],
                "island": health.get("island"),
            }
            if exp_errors:
                status_payload["experimental"] = exp_errors
            status_payload.update(server_said)
            emit_json(status_payload)
            return 0
        say("[OK] 运行中：http://127.0.0.1:%d" % port)
        say("     MCP 地址：http://127.0.0.1:%d/mcp" % port)
        if mode:
            say("     服务模式：%s" % _mode_label(mode))
        if server_said.get("server") == NEW_SERVER:
            say("     服务版本：新版（TypeScript，试用中）")
        say("     已就绪目标：%s" % _format_target_ids_line(probe["target_ids"], health))  # type: ignore[arg-type]
        if server_said.get("server_note"):
            say("[!] %s" % server_said["server_note"])
        if exp_errors:
            isolated = "、".join("%s (%s)" % (k, v) for k, v in exp_errors.items())
            say("[!] 已隔离实验性目标异常（不影响其他目标）：%s" % isolated)
        return 0

    if probe["health_ok"] and not probe["lock_held"]:
        state, code, msg = (
            "port_in_use_by_other_paihuo",
            "port_in_use_by_other_paihuo",
            "端口 %d 上有其他 paihuo 在运行，不是当前目录（%s）的服务。" % (port, install_dir),
        )
        hints = ["请用 --port 查看或指定正确端口。"]
    elif probe["health_ok"] and probe["auth_status"] == 401:
        state, code, msg = (
            "auth_mismatch",
            "auth_mismatch",
            "端口 %d 上有服务在响应，但密钥与当前目录不匹配。" % port,
        )
        hints = ["请检查 api-key.txt 或更换端口。"]
    elif probe["lock_held"]:
        state, code, msg = (
            "unhealthy",
            "health_failed",
            "当前目录的进程仍在运行，但端口 %d 健康检查未通过。" % port,
        )
        hints = ["运行 paihuo doctor 或 paihuo logs 查看原因。"]
    elif port_listening(port):
        holder = describe_port_holder(port)
        who = "（%s）" % holder if holder else ""
        state, code, msg = (
            "port_in_use",
            "port_in_use",
            "端口 %d 已被其他程序占用%s。" % (port, who),
        )
        hints = ["请用 --port 指定其他端口，或停掉占用程序。"]
    else:
        state, code, msg = (
            "stopped",
            "not_running",
            "未运行（端口 %d）。" % port,
        )
        hints = ["运行 paihuo start 启动服务。"]

    if JSON_MODE:
        payload: Dict[str, object] = {
            "ok": False,
            "command": "status",
            "state": state,
            "code": code,
            "message": msg,
            "install_dir": install_dir,
            "port": port,
            "hints": hints,
        }
        if code in ("port_in_use_by_other_paihuo", "port_in_use"):
            payload["suggested_port"] = port + 1 if port < 65535 else port - 1
        emit_json(payload)
        return 1
    prefix = "[X]" if state in ("auth_mismatch", "unhealthy", "port_in_use") else "[!]"
    say("%s %s" % (prefix, msg))
    say("    %s" % hints[0])
    return 1


def cmd_doctor(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    port = effective_port(install_dir, args.port)
    failures = 0
    checks: List[Dict[str, object]] = []
    target_ids: List[str] = []
    targets_by_tier: Dict[str, List[str]] = {"standard": [], "experimental": []}
    experimental_errors: Dict[str, str] = {}

    def ok(name: str, msg: str) -> None:
        checks.append({"name": name, "status": "ok", "message": msg})
        say("[OK] " + msg)

    def warn(name: str, msg: str) -> None:
        checks.append({"name": name, "status": "warn", "message": msg})
        say("[!] " + msg)

    def fail(name: str, msg: str, fix: str) -> None:
        nonlocal failures
        failures += 1
        checks.append({"name": name, "status": "fail", "message": msg, "fix": fix})
        say("[X] " + msg)
        say("    修复：" + fix)

    say("paihuo 环境与服务体检（目录：%s，端口：%d）" % (install_dir, port))
    say("")

    if sys.version_info >= (3, 9):
        ok("python", "Python 版本：%d.%d.%d" % sys.version_info[:3])
    else:
        fail(
            "python",
            "Python 版本过低：%d.%d.%d（需要 3.9 及以上）" % sys.version_info[:3],
            "安装 Python 3.9+ 后重新运行 install.sh。",
        )

    if os.path.isfile(os.path.join(install_dir, "paihuo.py")):
        ok("core_file", "核心文件 paihuo.py 存在")
    else:
        fail("core_file", "缺少 paihuo.py：%s" % install_dir, "重新运行 install.sh 安装。")
    server_said = server_fields(install_dir, look=True)
    if server_said.get("server_note"):
        warn("server", str(server_said["server_note"]))
    elif server_said:
        ok("server", "用的是新版服务（TypeScript，试用中），下次也能启动")

    key_path = os.path.join(install_dir, "api-key.txt")
    if not os.path.exists(key_path):
        fail("api_key", "缺少密钥文件 api-key.txt", "运行 paihuo init 自动生成。")
    else:
        try:
            key = read_api_key(install_dir)
            mode = os.stat(key_path).st_mode & 0o777
            if mode & 0o077:
                fail("api_key", "密钥文件权限过宽（%o）" % mode, "执行 chmod 600 %s 或运行 paihuo init。" % shlex.quote(key_path))
            elif key:
                ok("api_key", "密钥文件正常（权限 %o）" % mode)
        except CliError as exc:
            fail("api_key", exc.message, "删除空文件后运行 paihuo init。")

    for name in CONFIG_FILES:
        cfg_path = os.path.join(install_dir, name)
        if not os.path.exists(cfg_path):
            warn("config:" + name, "配置文件尚未创建：%s（可运行 paihuo init）" % name)
            continue
        try:
            items = validate_json_list_file(cfg_path)
            ok("config:" + name, "配置 %s 有效（%d 项）" % (name, len(items)))
        except CliError as exc:
            fail("config:" + name, exc.message, "修正该文件 JSON 语法，或备份删除后运行 paihuo init。")

    probe = _probe_owned_service(install_dir, port)
    if probe["owned"]:
        target_ids = list(probe["target_ids"])  # type: ignore[arg-type]
        targets_by_tier = probe["targets_by_tier"]  # type: ignore[assignment]
        experimental_errors = probe["experimental_errors"]  # type: ignore[assignment]
        health = probe["health"] or {}
        answered = probe["targets"] is not None
        ok("service", "服务运行正常，/health %s" % ("与 /targets 鉴权均通过" if answered else "和密钥检查通过"))
        say("     目标：%s" % _format_target_ids_line(target_ids, health))
        for exp_name, exp_reason in experimental_errors.items():
            warn(
                "experimental:" + exp_name,
                "实验性目标 %s 异常（已隔离，不影响其他目标）：%s" % (exp_name, exp_reason),
            )
        if not answered and health.get("island") == "error":
            fail(
                "targets",
                "/targets 没有马上回答，Vibe Island 响应异常",
                "退出 Vibe Island 再打开，然后重新运行 paihuo doctor。",
            )
        elif not answered:
            warn("targets", "/targets 没有马上回答：可能在等 Vibe Island 或远端节点，最多要等 1 分钟")
    elif probe["health_ok"] and not probe["lock_held"]:
        fail("service", "端口 %d 被其他目录的 paihuo 占用" % port, "改用其他端口启动，例如 paihuo start --port %d。" % (port + 1 if port < 65535 else port - 1))
    elif probe["lock_held"]:
        fail("service", "进程在运行但端口 %d 未通过健康检查" % port, "运行 paihuo logs 查看错误原因，或 paihuo restart。")
    elif port_listening(port):
        holder = describe_port_holder(port)
        who = "（%s）" % holder if holder else ""
        alt_port = port + 1 if port < 65535 else port - 1
        fail(
            "service",
            "端口 %d 已被其他程序占用%s" % (port, who),
            "换用其他端口启动，例如 paihuo start --port %d，或先停掉占用该端口的程序。" % alt_port,
        )
    else:
        fail("service", "服务当前未运行（端口 %d）" % port, "运行 paihuo start 启动服务。")

    tools = detect_local_tools()
    cli_names = [str(c["name"]) for c in tools["clis"]]  # type: ignore[index]
    if cli_names:
        ok("clis", "本机可用命令行工具：%s" % "、".join(cli_names))
    elif tools["examples_error"]:
        warn("clis", "示例配置不可用，没有检查命令行工具：%s" % tools["examples_error"])
    else:
        warn("clis", "未检测到 claude/codex/codebuddy/dsh/grok/opencode（不影响 mock 自检；安装后运行 paihuo init --refresh）")
    if tools["npx"]:
        ok("npx", "检测到 npx：%s" % tools["npx"])
    else:
        warn("npx", "未检测到 npx（如要用 Claude/Codex ACP 目标，需先安装 Node.js）")
    if tools["island"]:
        ok("island", "检测到 Vibe Island CLI")
    else:
        warn("island", "未安装 Vibe Island CLI（可选，不影响本地目标）")

    in_path = bool(shutil.which("paihuo"))
    if in_path:
        ok("path", "PATH 中可直接调用 paihuo 命令")
    else:
        warn("path", "当前 PATH 中未找到 paihuo（重新打开终端，或检查 ~/.local/bin 是否在 PATH 中）")

    scan_result = scan_all_targets(
        install_dir,
        port,
        probe=probe if probe["owned"] else None,
        tools=tools,
    )
    if JSON_MODE:
        doctor_payload: Dict[str, object] = {
            "ok": failures == 0,
            "command": "doctor",
            "exit_code": EXIT_ERROR if failures else EXIT_OK,
            "install_dir": install_dir,
            "port": port,
            "failures": failures,
            "checks": checks,
            "target_ids": target_ids,
            "targets_by_tier": targets_by_tier,
            "detected_clis": cli_names,
            "in_path": in_path,
            "scanned_targets": scan_result["targets"],
            "scan_summary": scan_result["summary"],
        }
        if experimental_errors:
            doctor_payload["experimental"] = experimental_errors
        emit_json(doctor_payload)
        return EXIT_ERROR if failures else EXIT_OK

    say("")
    say("目标状态扫描：")
    _print_scan_targets(scan_result)
    say("")
    if failures:
        say("体检完成：发现 %d 项需要处理的问题（见上方 [X]）。" % failures)
        return EXIT_ERROR
    say("体检完成：未发现阻塞问题。")
    return EXIT_OK


def cmd_scan(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    port = effective_port(install_dir, args.port)
    tier_filter = (args.tier or "all").strip().lower()
    if tier_filter not in ("all", "standard", "experimental"):
        raise CliError(
            "无效的 --tier 参数：%r（可选：all、standard、experimental）。" % (args.tier,),
            hints=["请使用 --tier all、--tier standard 或 --tier experimental。"],
            code="invalid_args",
        )
    status_filter = (args.status or "all").strip().lower()
    if status_filter != "all" and status_filter not in TARGET_STATUS_LABELS:
        raise CliError(
            "无效的 --status 参数：%r（可选：all 或 %s）。"
            % (args.status, "、".join(TARGET_STATUS_LABELS.keys())),
            hints=["示例：paihuo scan --status needs_login --json。"],
            code="invalid_args",
        )
    service_running = is_lock_held(install_dir)
    probe: Optional[Dict[str, object]] = None
    if service_running:
        probed = _probe_owned_service(install_dir, port)
        if probed.get("owned"):
            probe = probed
    scan_result = scan_all_targets(install_dir, port, probe=probe)
    all_targets = scan_result["targets"] if isinstance(scan_result.get("targets"), list) else []
    filtered: List[Dict[str, object]] = []
    for item in all_targets:
        if not isinstance(item, dict):
            continue
        if tier_filter != "all" and item.get("tier") != tier_filter:
            continue
        if status_filter != "all" and item.get("status") != status_filter:
            continue
        filtered.append(item)
    summary = _build_scan_summary(filtered)
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "scan",
                "exit_code": EXIT_OK,
                "install_dir": install_dir,
                "port": port,
                "service_running": bool(probe),
                "tier_filter": tier_filter,
                "status_filter": status_filter,
                "summary": summary,
                "targets": filtered,
            }
        )
        return EXIT_OK
    say("paihuo 全机目标扫描（目录：%s，端口：%d）" % (install_dir, port))
    say("")
    if not filtered:
        say("没有匹配筛选条件的目标。")
    else:
        _print_scan_targets({"targets": filtered, "summary": summary})
    return EXIT_OK


def _normalize_mcp_client(raw: Optional[str]) -> str:
    value = (raw or "all").strip().lower()
    aliases = {
        "all": "all",
        "claude-code": "claude-code",
        "claude": "claude-code",
        "cursor": "cursor",
        "generic": "generic",
        "http": "generic",
    }
    if value not in aliases:
        raise CliError(
            "无效的 --client 参数：%r（可选：all、claude-code、cursor、generic）。" % (raw,),
            hints=["示例：paihuo mcp-config --client claude-code。"],
            code="invalid_args",
        )
    return aliases[value]


def _validate_mcp_server_name(raw: Optional[str]) -> str:
    text = (raw or "paihuo").strip()
    if not text or text.startswith("-") or not LABEL_RE.match(text) or ".." in text:
        raise CliError(
            "无效的 --name 参数：%r。" % (raw,),
            hints=["只能包含字母、数字、点、短横线或下划线（1 到 64 个字符，不能以短横线开头）。"],
            code="invalid_args",
        )
    return text


def build_mcp_client_configs(
    server_name: str,
    mcp_url: str,
    key_path: str,
    token_value: str,
    include_token: bool,
) -> Dict[str, Dict[str, object]]:
    auth_header = "Bearer " + token_value
    curl_auth = (
        "Authorization: Bearer %s" % token_value
        if include_token
        else "Authorization: Bearer $(cat %s)" % shlex.quote(key_path)
    )
    if include_token:
        claude_cmd = (
            "claude mcp add --transport http %s %s --header %s"
            % (
                shlex.quote(server_name),
                shlex.quote(mcp_url),
                shlex.quote("Authorization: Bearer " + token_value),
            )
        )
    else:
        # Use double quotes so $(cat ...) expands in the user's shell when pasted.
        claude_cmd = (
            'claude mcp add --transport http %s %s --header "Authorization: Bearer $(cat %s)"'
            % (shlex.quote(server_name), shlex.quote(mcp_url), shlex.quote(key_path))
        )
    curl_header = (
        shlex.quote(curl_auth)
        if include_token
        else '"Authorization: Bearer $(cat %s)"' % shlex.quote(key_path)
    )
    curl_check = (
        "curl -sS -X POST %s -H %s -H 'Content-Type: application/json' "
        "-d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"targets\",\"arguments\":{}}}'"
        % (shlex.quote(mcp_url), curl_header)
    )
    return {
        "claude-code": {
            "label": "Claude Code",
            "config_file": ".mcp.json（项目级）或 ~/.claude.json（用户级）",
            "cli_command": claude_cmd,
            "config": {
                "mcpServers": {
                    server_name: {
                        "type": "http",
                        "url": mcp_url,
                        "headers": {"Authorization": auth_header},
                    }
                }
            },
        },
        "cursor": {
            "label": "Cursor",
            "config_file": "~/.cursor/mcp.json（全局）或 .cursor/mcp.json（项目级）",
            "config": {
                "mcpServers": {
                    server_name: {
                        "url": mcp_url,
                        "headers": {"Authorization": auth_header},
                    }
                }
            },
        },
        "generic": {
            "label": "通用 MCP (Streamable HTTP)",
            "config_file": "通用 MCP Streamable HTTP 客户端配置文件",
            "config": {
                "mcpServers": {
                    server_name: {
                        "transport": "streamable-http",
                        "url": mcp_url,
                        "headers": {"Authorization": auth_header},
                    }
                }
            },
            "curl_check": curl_check,
        },
    }


def cmd_mcp_config(args: argparse.Namespace) -> int:
    if args.mask and args.include_token:
        raise CliError(
            "不能同时使用 --mask 和 --include-token/--raw。",
            hints=["请只保留其中一个选项。"],
            code="invalid_args",
        )
    client = _normalize_mcp_client(args.client)
    server_name = _validate_mcp_server_name(args.name)
    install_dir = resolve_dir(args.dir)
    port = effective_port(install_dir, args.port)
    key = read_api_key(install_dir)
    key_path = os.path.join(install_dir, "api-key.txt")
    http_url = "http://127.0.0.1:%d" % port
    mcp_url = http_url + "/mcp"
    if JSON_MODE:
        include_token = bool(args.include_token)
    else:
        include_token = not bool(args.mask)
    token_value = key if include_token else "<PAIHUO_API_KEY>"
    all_clients = build_mcp_client_configs(server_name, mcp_url, key_path, token_value, include_token)
    selected_clients = all_clients if client == "all" else {client: all_clients[client]}

    if JSON_MODE:
        payload: Dict[str, object] = {
            "ok": True,
            "command": "mcp-config",
            "exit_code": EXIT_OK,
            "install_dir": install_dir,
            "port": port,
            "http_url": http_url,
            "mcp_url": mcp_url,
            "key_path": key_path,
            "key_masked": mask_key(key),
            "token_included": include_token,
            "server_name": server_name,
            "client": client,
            "clients": selected_clients,
        }
        if client != "all":
            payload["config"] = selected_clients[client]["config"]
        emit_json(payload)
        return EXIT_OK

    for idx, (_key_name, spec) in enumerate(selected_clients.items()):
        if idx > 0:
            say("")
        say("=== %s ===" % spec["label"])
        say("配置文件：%s" % spec["config_file"])
        if spec.get("cli_command"):
            say("一键命令：%s" % spec["cli_command"])
        say(json.dumps(spec["config"], ensure_ascii=False, indent=2))
        if spec.get("curl_check"):
            say("连通检查：%s" % spec["curl_check"])
    if include_token:
        err_say("[!] 以上配置包含本机 Bearer Token，请勿提交到 Git 或公开分享；加 --mask 可输出占位符。")
    return EXIT_OK


def cmd_logs(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    if args.lines < 1:
        raise CliError("行数必须为正整数。", code="invalid_args")
    filename = "stdout.log" if args.stdout else "stderr.log"
    path = os.path.join(install_dir, filename)
    lines = read_tail_lines(path, limit=args.lines)
    source = filename
    if not lines and not args.stdout and read_service_meta(install_dir).get("mode") == "systemd":
        lines = _systemd_journal_tail(effective_label(install_dir), limit=args.lines)
        if lines:
            source = "journalctl"
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "logs",
                "install_dir": install_dir,
                "source": source,
                "path": path,
                "lines": lines,
            }
        )
        return 0
    if not lines:
        say("暂无日志（%s）。" % path)
        return 0
    for line in lines:
        say(line)
    return 0


def cmd_key(args: argparse.Namespace) -> int:
    if args.raw and JSON_MODE:
        raise CliError(
            "安全起见，--json 模式不输出明文密钥。",
            hints=["如需读取密钥文件路径请使用 paihuo key --json，或仅在本地管道中使用 paihuo key --raw。"],
            code="invalid_args",
        )
    install_dir = resolve_dir(args.dir)
    key = read_api_key(install_dir)
    if args.raw:
        say(key)
        return 0
    port = effective_port(install_dir)
    key_path = os.path.join(install_dir, "api-key.txt")
    masked = mask_key(key)
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "key",
                "install_dir": install_dir,
                "key_path": key_path,
                "key_masked": masked,
                "http_url": "http://127.0.0.1:%d" % port,
                "mcp_url": "http://127.0.0.1:%d/mcp" % port,
            }
        )
        return 0
    say("密钥（已脱敏）：%s" % masked)
    say("密钥文件路径：  %s" % key_path)
    say("HTTP 调用示例： curl -sS -H \"Authorization: Bearer $(paihuo key --raw)\" http://127.0.0.1:%d/targets" % port)
    say("MCP 地址：      http://127.0.0.1:%d/mcp（请求头带 Authorization: Bearer <密钥>）" % port)
    say("如需输出完整密钥，请运行：paihuo key --raw")
    return 0


def _is_safe_to_purge(path: str) -> bool:
    if os.path.islink(path):
        return False
    real = os.path.realpath(path)
    home = os.path.realpath(default_home())
    if real in ("/", home):
        return False
    if real == os.path.dirname(home):
        return False
    if not os.path.isfile(os.path.join(real, "paihuo.py")):
        return False
    if not (
        os.path.isfile(os.path.join(real, "paihuo_cli.py"))
        or os.path.isfile(os.path.join(real, "service.json"))
    ):
        return False
    return True


def _is_paihuo_wrapper(path: str, install_dir: Optional[str] = None) -> bool:
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(1024)
        if WRAPPER_MARKER not in head:
            return False
        if install_dir is not None:
            cli_raw = os.path.join(install_dir, "paihuo_cli.py")
            cli_real = os.path.realpath(cli_raw)
            if (
                shlex.quote(cli_raw) not in head
                and shlex.quote(cli_real) not in head
                and cli_raw not in head
                and cli_real not in head
            ):
                return False
        return True
    except OSError:
        return False


@_not_during_a_switch
def cmd_uninstall(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    meta = read_service_meta(install_dir)
    label = effective_label(install_dir, explicit_label=args.label)

    _stop_current(install_dir, explicit_label=label)
    if is_lock_held(install_dir):
        raise CliError(
            "服务进程仍在运行，已中止卸载（不会在运行中删除文件）。",
            hints=["请先运行 paihuo stop 确认服务退出后再执行 uninstall。"],
            code="stop_failed",
        )
    removed_service = False
    notes: List[str] = []
    try:
        if platform.system() == "Darwin" and shutil.which("launchctl"):
            if remove_launchd(install_dir, label):
                removed_service = True
                say("[OK] 已移除 launchd 服务：%s" % label)
        if platform.system() == "Linux" and shutil.which("systemctl"):
            if remove_systemd(install_dir, label):
                removed_service = True
                say("[OK] 已移除 systemd 用户服务：%s" % label)
    except CliError as exc:  # The service file cannot be read or deleted. The rest can go nevertheless.
        notes.append("%s（%s）。请自己检查并删除它，否则下次登录时系统可能还会启动 paihuo。" % (exc.message, exc.detail))

    candidates: List[str] = []
    if args.bin_dir:
        candidates.append(os.path.join(os.path.abspath(os.path.expanduser(args.bin_dir)), "paihuo"))
    else:
        meta_bin = meta.get("bin_path")
        if isinstance(meta_bin, str) and meta_bin:
            candidates.append(meta_bin)
        candidates.append(os.path.join(default_bin_dir(), "paihuo"))

    seen = set()
    removed_wrapper = False
    removed_wrapper_paths: List[str] = []
    for wrapper in candidates:
        norm = os.path.normpath(wrapper)
        if norm in seen:
            continue
        seen.add(norm)
        if _is_paihuo_wrapper(norm, install_dir=install_dir):
            try:
                os.unlink(norm)
                removed_wrapper = True
                removed_wrapper_paths.append(norm)
                say("[OK] 已移除命令入口：%s" % norm)
            except OSError as exc:
                say("[!] 无法移除命令入口 %s：%s" % (norm, exc))

    cleaned_rc: List[str] = []
    if removed_wrapper:
        cleaned_rc = remove_shell_rc_block()
        for rc_path in cleaned_rc:
            say("[OK] 已清理 shell 配置中的 PATH 块：%s" % rc_path)

    purged = False
    if args.purge:
        if os.path.exists(install_dir) or os.path.islink(install_dir):
            if not _is_safe_to_purge(install_dir):
                raise CliError(
                    "出于安全考虑，拒绝删除非 paihuo 安装目录或符号链接：%s" % install_dir,
                    hints=["请确认 --dir 指向包含 paihuo.py 的实际安装目录。"],
                    code="unsafe_purge",
                )
            shutil.rmtree(install_dir)
            purged = True
            say("[OK] 已删除安装与数据目录：%s" % install_dir)
    else:
        say("[OK] 卸载完成。配置、密钥与日志仍保留在：%s" % install_dir)
        say("     如需一并删除数据目录，请加上 --purge。")
        copies = _kept_copies(install_dir)
        if copies:
            notes.append("旧服务文件的副本还在，里面可能有你加的变量，不需要就删除：%s。" % "、".join(copies))
    service_note = "".join(notes) or None
    if service_note:
        say("[!] " + service_note)
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "uninstall",
                "install_dir": install_dir,
                "removed_service": removed_service,
                "service_note": service_note,
                "removed_wrappers": removed_wrapper_paths,
                "cleaned_rc_files": cleaned_rc,
                "purged": purged,
            }
        )
    return 0


def run_plugin_check(cmd: Sequence[str], **options: object) -> "subprocess.CompletedProcess[str]":
    """subprocess.run() would kill the check on Ctrl-C, and the plugin would go on."""
    proc = subprocess.Popen(cmd, **options)
    try:
        stdout, stderr = proc.communicate()
    except KeyboardInterrupt:
        proc.terminate()  # Ctrl-C has told it already, but a plain SIGINT has not.
        proc.communicate()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def cmd_check_plugin(args: argparse.Namespace) -> int:
    global JSON_MODE
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    raw_args = list(args.plugin_args)
    forwarded: List[str] = []
    positionals = 0
    expect_value = False
    after_double_dash = False
    wants_help = bool(getattr(args, "help", False))
    for item in raw_args:
        if expect_value:
            forwarded.append(item)
            expect_value = False
            continue
        if after_double_dash:
            positionals += 1
            if positionals > 1:
                raise CliError(
                    "插件检查只能指定一个目录参数。",
                    hints=["用法：paihuo check-plugin <目录> [--target <目标>] [--prompt <文本>] [--json]"],
                    code="invalid_args",
                )
            forwarded.append(item)
            continue
        if item == "--":
            after_double_dash = True
            forwarded.append(item)
            continue
        if item == "--json":
            JSON_MODE = True
            continue
        if item == "--verbose":
            continue
        if item in ("-h", "--help"):
            wants_help = True
            continue
        if item in ("--target", "--prompt"):
            forwarded.append(item)
            expect_value = True
            continue
        if item.startswith(("--target=", "--prompt=")):
            forwarded.append(item)
            continue
        if item.startswith("-"):
            raise CliError(
                "不支持的插件检查选项：%s" % item,
                hints=["用法：paihuo check-plugin <目录> [--target <目标>] [--prompt <文本>] [--json]"],
                code="invalid_args",
            )
        positionals += 1
        if positionals > 1:
            raise CliError(
                "插件检查只能指定一个目录参数。",
                hints=["用法：paihuo check-plugin <目录> [--target <目标>] [--prompt <文本>] [--json]"],
                code="invalid_args",
            )
        forwarded.append(item)
    if wants_help:
        if JSON_MODE:
            emit_json({"ok": True, "command": "check-plugin", "exit_code": EXIT_OK, "usage": HELP_TEXT.rstrip()})
        else:
            say(HELP_TEXT.rstrip())
        return EXIT_OK
    if expect_value:
        raise CliError(
            "选项 %s 缺少参数值。" % forwarded[-1],
            hints=["用法：paihuo check-plugin <目录> [--target <目标>] [--prompt <文本>] [--json]"],
            code="invalid_args",
        )
    if positionals == 0:
        raise CliError(
            "请指定插件目录路径，例如：paihuo check-plugin examples/plugin-echo。",
            hints=["用法：paihuo check-plugin <目录> [--target <目标>] [--prompt <文本>]"],
            code="invalid_args",
        )
    server, server_said = server_for_once(install_dir)
    cmd = server_command(install_dir, default_python_bin(), server, check=forwarded)
    env = server_environment(server)
    if JSON_MODE:
        pipes = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        done = run_plugin_check(cmd, cwd=install_dir, env=env, text=True, **pipes)
        stdout_lines = done.stdout.splitlines()
        stderr_lines = done.stderr.splitlines()
        failures = [line for line in stdout_lines if line.startswith("FAIL")]
        if done.returncode == 0:
            rc = EXIT_OK
        elif done.returncode == 2 or any(line.startswith("usage: paihuo.py") for line in stderr_lines):
            rc = EXIT_USAGE
        else:
            rc = EXIT_ERROR
        payload: Dict[str, object] = {
            "ok": rc == EXIT_OK,
            "command": "check-plugin",
            "exit_code": rc,
            "install_dir": install_dir,
            "args": forwarded,
            "passed": rc == EXIT_OK,
            "failures": failures,
            "stdout_lines": stdout_lines,
            "stderr_lines": stderr_lines,
            **server_said,
        }
        if rc != EXIT_OK:
            payload["code"] = "invalid_args" if rc == EXIT_USAGE else "plugin_check_failed"
            payload["message"] = failures[0] if failures else (stderr_lines[0] if stderr_lines else "插件自查未通过。")
            payload["hints"] = ["请根据 failures 或 stdout_lines 修正插件清单与程序后重试。"]
        emit_json(payload)
        return rc
    return run_plugin_check(cmd, cwd=install_dir, env=env).returncode


def cmd_serve(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    port = effective_port(install_dir, args.port)
    server, server_said = server_for_once(install_dir)
    env = server_environment(server)
    env["PAIHUO_PORT"] = str(port)
    env["PATH"] = build_service_path()
    cmd = server_command(install_dir, default_python_bin(), server)
    if JSON_MODE:
        done = subprocess.run(cmd, cwd=install_dir, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if done.returncode == 0:
            emit_json(
                {
                    "ok": True,
                    "command": "serve",
                    "exit_code": EXIT_OK,
                    "status": "stopped",
                    "install_dir": install_dir,
                    "port": port,
                    **server_said,
                }
            )
            return EXIT_OK
        extra_lines = done.stderr.splitlines() or ["paihuo exited with code %d" % done.returncode]
        reason, hints, tail = diagnose_stderr(install_dir, port, extra_lines=extra_lines)
        emit_json(
            {
                "ok": False,
                "command": "serve",
                "exit_code": EXIT_ERROR,
                "code": "serve_failed",
                "message": reason,
                "hints": hints,
                "stderr_tail": tail[-10:],
                "install_dir": install_dir,
                "port": port,
                **server_said,
            }
        )
        return EXIT_ERROR
    try:
        done = subprocess.run(cmd, cwd=install_dir, env=env)
        return done.returncode
    except KeyboardInterrupt:
        return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paihuo",
        add_help=False,
        allow_abbrev=False,
    )

    def _add_common(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        subparser.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS)

    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--json", action="store_true", default=False)
    parser.add_argument("--verbose", action="store_true", default=False)

    sub = parser.add_subparsers(dest="command")

    p_setup = sub.add_parser("setup", add_help=False, allow_abbrev=False)
    p_setup.add_argument("--dir")
    p_setup.add_argument("--port")
    p_setup.add_argument("--bin-dir")
    p_setup.add_argument("--label")
    p_setup.add_argument("--no-start", action="store_true")
    p_setup.add_argument("--no-service", action="store_true")
    p_setup.add_argument("--no-path-edit", action="store_true")
    p_setup.add_argument("--refresh-targets", action="store_true")
    p_setup.add_argument("-h", "--help", action="store_true")
    _add_common(p_setup)
    p_setup.set_defaults(func=cmd_setup)

    p_init = sub.add_parser("init", add_help=False, allow_abbrev=False)
    p_init.add_argument("--dir")
    p_init.add_argument("--refresh", action="store_true")
    p_init.add_argument("-h", "--help", action="store_true")
    _add_common(p_init)
    p_init.set_defaults(func=cmd_init)

    p_start = sub.add_parser("start", add_help=False, allow_abbrev=False)
    p_start.add_argument("--dir")
    p_start.add_argument("--port")
    p_start.add_argument("--label")
    p_start.add_argument("--no-service", action="store_true")
    p_start.add_argument("-h", "--help", action="store_true")
    _add_common(p_start)
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", add_help=False, allow_abbrev=False)
    p_stop.add_argument("--dir")
    p_stop.add_argument("--label")
    p_stop.add_argument("-h", "--help", action="store_true")
    _add_common(p_stop)
    p_stop.set_defaults(func=cmd_stop)

    p_restart = sub.add_parser("restart", add_help=False, allow_abbrev=False)
    p_restart.add_argument("--dir")
    p_restart.add_argument("--port")
    p_restart.add_argument("--label")
    p_restart.add_argument("--no-service", action="store_true")
    p_restart.add_argument("-h", "--help", action="store_true")
    _add_common(p_restart)
    p_restart.set_defaults(func=cmd_restart)

    p_status = sub.add_parser("status", add_help=False, allow_abbrev=False)
    p_status.add_argument("--dir")
    p_status.add_argument("--port")
    p_status.add_argument("-h", "--help", action="store_true")
    _add_common(p_status)
    p_status.set_defaults(func=cmd_status)

    p_doctor = sub.add_parser("doctor", add_help=False, allow_abbrev=False)
    p_doctor.add_argument("--dir")
    p_doctor.add_argument("--port")
    p_doctor.add_argument("-h", "--help", action="store_true")
    _add_common(p_doctor)
    p_doctor.set_defaults(func=cmd_doctor)

    p_scan = sub.add_parser("scan", add_help=False, allow_abbrev=False)
    p_scan.add_argument("--dir")
    p_scan.add_argument("--port")
    p_scan.add_argument("--tier", default="all")
    p_scan.add_argument("--status", default="all")
    p_scan.add_argument("-h", "--help", action="store_true")
    _add_common(p_scan)
    p_scan.set_defaults(func=cmd_scan)

    p_mcp = sub.add_parser("mcp-config", add_help=False, allow_abbrev=False)
    p_mcp.add_argument("--dir")
    p_mcp.add_argument("--port")
    p_mcp.add_argument("--client", default="all")
    p_mcp.add_argument("--name", default="paihuo")
    p_mcp.add_argument("--mask", action="store_true")
    p_mcp.add_argument("--include-token", "--raw", dest="include_token", action="store_true")
    p_mcp.add_argument("-h", "--help", action="store_true")
    _add_common(p_mcp)
    p_mcp.set_defaults(func=cmd_mcp_config)

    p_logs = sub.add_parser("logs", add_help=False, allow_abbrev=False)
    p_logs.add_argument("--dir")
    p_logs.add_argument("-n", "--lines", type=int, default=50)
    p_logs.add_argument("--stdout", action="store_true")
    p_logs.add_argument("-h", "--help", action="store_true")
    _add_common(p_logs)
    p_logs.set_defaults(func=cmd_logs)

    p_key = sub.add_parser("key", add_help=False, allow_abbrev=False)
    p_key.add_argument("--dir")
    p_key.add_argument("--raw", action="store_true")
    p_key.add_argument("-h", "--help", action="store_true")
    _add_common(p_key)
    p_key.set_defaults(func=cmd_key)

    p_uninstall = sub.add_parser("uninstall", add_help=False, allow_abbrev=False)
    p_uninstall.add_argument("--dir")
    p_uninstall.add_argument("--bin-dir")
    p_uninstall.add_argument("--label")
    p_uninstall.add_argument("--purge", action="store_true")
    p_uninstall.add_argument("-h", "--help", action="store_true")
    _add_common(p_uninstall)
    p_uninstall.set_defaults(func=cmd_uninstall)

    p_check = sub.add_parser("check-plugin", add_help=False, allow_abbrev=False)
    p_check.add_argument("--dir")
    p_check.add_argument("-h", "--help", action="store_true")
    _add_common(p_check)
    p_check.add_argument("plugin_args", nargs=argparse.REMAINDER)
    p_check.set_defaults(func=cmd_check_plugin)

    p_serve = sub.add_parser("serve", add_help=False, allow_abbrev=False)
    p_serve.add_argument("--dir")
    p_serve.add_argument("--port")
    p_serve.add_argument("-h", "--help", action="store_true")
    _add_common(p_serve)
    p_serve.set_defaults(func=cmd_serve)

    for name in PARTS:  # main() takes them; here an unknown command names them.
        sub.add_parser(name, add_help=False)

    def _refuse(message: str) -> None:
        raise CliError(
            "命令行参数有误：%s" % message,
            hints=["运行 paihuo --help 查看支持的命令与选项。"],
            code="invalid_args",
        )

    parser.error = _refuse  # type: ignore[method-assign]
    for subparser in sub.choices.values():
        subparser.error = _refuse  # type: ignore[method-assign]

    return parser


def load_part(name: str):
    """A module of this command that only some of its words need. Without it, all others still work."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:  # PYTHONSAFEPATH leaves it out.
        sys.path.insert(0, here)
    # As a script this file is __main__. An import under its own name would load it
    # again, with a JSON_MODE and a CliError of its own.
    sys.modules.setdefault("paihuo_cli", sys.modules[__name__])
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        raise CliError(
            "安装不完整：找不到 %s.py。" % name,
            hints=["重新运行安装脚本。"],
            code="missing_file",
        )


def _guess_command(argv: Sequence[str]) -> str:
    for item in argv:
        if not item.startswith("-"):
            return item
    return ""


def main(argv: Optional[Sequence[str]] = None) -> int:
    global JSON_MODE
    args_list = list(sys.argv[1:] if argv is None else argv)
    prev_json_mode = JSON_MODE
    JSON_MODE = ("--json" in args_list) or _env_truthy("PAIHUO_JSON")
    cmd_name = _guess_command(args_list)
    try:
        if not args_list:
            if JSON_MODE:
                emit_json({"ok": True, "command": "help", "usage": HELP_TEXT.rstrip()})
            else:
                say(HELP_TEXT.rstrip())
            return 0
        if args_list[0] in ("-h", "--help", "help"):
            if JSON_MODE:
                emit_json({"ok": True, "command": "help", "usage": HELP_TEXT.rstrip()})
            else:
                say(HELP_TEXT.rstrip())
            return 0

        parser = build_parser()
        verbose = "--verbose" in args_list
        try:
            if cmd_name in PARTS:
                args_list.remove(cmd_name)
                return int(load_part(PARTS[cmd_name]).main(cmd_name, args_list))
            args = parser.parse_args(args_list)
            JSON_MODE = bool(JSON_MODE or getattr(args, "json", False))
            if getattr(args, "help", False):
                if JSON_MODE:
                    emit_json({"ok": True, "command": "help", "usage": HELP_TEXT.rstrip()})
                else:
                    say(HELP_TEXT.rstrip())
                return 0
            func = getattr(args, "func", None)
            if func is None:
                if JSON_MODE:
                    emit_json({"ok": True, "command": "help", "usage": HELP_TEXT.rstrip()})
                else:
                    say(HELP_TEXT.rstrip())
                return 0
            return int(func(args))
        except CliError as exc:
            if JSON_MODE:
                payload: Dict[str, object] = {
                    "ok": False,
                    "command": cmd_name,
                    "exit_code": exc.exit_code,
                    "code": exc.code,
                    "message": exc.message,
                    "detail": exc.detail,
                    "hints": exc.hints,
                }
                if exc.extra:
                    payload.update(exc.extra)
                emit_json(payload)
            else:
                err_say(format_cli_error(exc))
            return exc.exit_code
        except KeyboardInterrupt:
            if JSON_MODE:
                emit_json(
                    {
                        "ok": False,
                        "command": cmd_name,
                        "exit_code": EXIT_CANCELLED,
                        "code": "cancelled",
                        "message": "操作已取消。",
                        "hints": [],
                    }
                )
            else:
                err_say("操作已取消。")
            return EXIT_CANCELLED
        except Exception as exc:
            if verbose:
                raise
            if JSON_MODE:
                emit_json(
                    {
                        "ok": False,
                        "command": cmd_name,
                        "exit_code": EXIT_ERROR,
                        "code": "unexpected_error",
                        "message": str(exc),
                        "hints": ["运行 paihuo doctor --json 排查；如需堆栈请加 --verbose。"],
                    }
                )
            else:
                err_say("[失败] 发生未预期错误：%s" % exc)
                err_say("建议：运行 paihuo doctor 排查；如需完整堆栈请加 --verbose。")
            return EXIT_ERROR
    finally:
        JSON_MODE = prev_json_mode


if __name__ == "__main__":
    raise SystemExit(main())
