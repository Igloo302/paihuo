#!/usr/bin/env python3
"""User-friendly CLI and service manager for paihuo (Python 3.9+ stdlib only)."""

from __future__ import annotations

import argparse
import fcntl
import http.client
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
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple

DEFAULT_PORT = 8977
DEFAULT_MAC_LABEL = "com.igloo.paihuo"
DEFAULT_LINUX_SERVICE = "paihuo"
LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PATH_BLOCK_START = "# >>> paihuo >>>"
PATH_BLOCK_END = "# <<< paihuo <<<"
HEALTH_TIMEOUT_SEC = 15.0
HEALTH_REPLY_SEC = 12.0  # /health may wait 2 s for ps, 5 s for Vibe Island and 2 s for ps again.
STOP_TIMEOUT_SEC = 6.0

CONFIG_FILES = (
    "acp-targets.json",
    "cli-targets.json",
    "a2a-targets.json",
    "nodes.json",
    "plugins.json",
)

# The entries for the CLIs that init looks for. They lie next to this file.
CLI_EXAMPLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cli-targets.example.json")

WRAPPER_MARKER = "# paihuo-cli-wrapper"

HELP_TEXT = """paihuo — 本机 AI 任务桥命令行工具

常用命令：
  paihuo status              查看服务运行状态与已就绪目标
  paihuo doctor              逐项检查环境、配置、权限和服务健康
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

常见选项：
  --dir PATH                 指定安装/数据目录（也可用 PAIHUO_HOME）
  --port PORT                指定监听端口（默认 8977，也可用 PAIHUO_PORT）
  --label NAME               指定 launchd/systemd 服务名（也可用 PAIHUO_SERVICE_LABEL）
  --no-service               不注册开机自启，改为普通后台进程启动
  --json                     输出单行 JSON 结果（适合 AI Agent / 脚本；也可用 PAIHUO_JSON=1）
  --help                     显示本帮助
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
    ):
        super().__init__(message)
        self.message = message
        self.hints = list(hints) if hints else []
        self.detail = detail
        self.code = code
        self.extra = dict(extra) if extra else {}


def emit_json(payload: Dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def say(text: str = "") -> None:
    if JSON_MODE:
        return
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def err_say(text: str) -> None:
    if JSON_MODE:
        return
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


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


def open_private(path: str, flags: int):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600)
    try:
        return os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


def atomic_write(path: str, content: str, mode: int = 0o600) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".paihuo-tmp-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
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
    allowed = ("port", "mode", "python", "label", "bin_path")
    clean = {k: meta[k] for k in allowed if k in meta and meta[k] is not None}
    atomic_write(service_meta_path(install_dir), json.dumps(clean, ensure_ascii=False, indent=2) + "\n", mode=0o600)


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


def extract_target_ids(targets_payload: object) -> List[str]:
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
    ids: List[str] = []
    for item in items:
        if isinstance(item, dict):
            tid = item.get("id")
            if isinstance(tid, str) and tid:
                ids.append(tid)
    return ids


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


def read_tail_lines(path: str, limit: int = 20) -> List[str]:
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - LOG_TAIL_MAX_BYTES)
            fh.seek(start)
            data = fh.read()
        text = data.decode("utf-8", "replace")
        lines = text.splitlines()
        if start > 0 and lines:
            lines = lines[1:]
        return lines[-limit:]
    except OSError:
        return []


def diagnose_stderr(
    install_dir: str, port: int, extra_lines: Optional[Sequence[str]] = None
) -> Tuple[str, List[str], List[str]]:
    tail = list(extra_lines) if extra_lines else read_tail_lines(os.path.join(install_dir, "stderr.log"), 20)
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


def launchd_plist_path(label: str, home: Optional[str] = None) -> str:
    return os.path.join(home or default_home(), "Library", "LaunchAgents", "%s.plist" % validate_label(label))


def render_launchd_plist(
    label: str,
    install_dir: str,
    python_bin: str,
    port: int,
    service_path: str,
    home: str,
) -> bytes:
    """Build launchd plist bytes with NO API key or secret values."""
    data = {
        "Label": validate_label(label),
        "ProgramArguments": [python_bin, os.path.join(install_dir, "paihuo.py")],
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
    return plistlib.dumps(data, sort_keys=True)


def _launchd_workdir(plist_path: str) -> Optional[str]:
    if not os.path.isfile(plist_path):
        return None
    try:
        with open(plist_path, "rb") as fh:
            data = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    existing_dir = data.get("WorkingDirectory") if isinstance(data, dict) else None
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


def _launchd_domain() -> str:
    return "gui/%d" % os.getuid()


def start_launchd(
    install_dir: str,
    label: str,
    python_bin: str,
    port: int,
    service_path: str,
    home: str,
) -> Tuple[str, bool, Optional[bytes]]:
    """Install/reload launchd agent; returns (plist_path, existed_before, backup_bytes)."""
    plist_path = launchd_plist_path(label, home=home)
    check_launchd_conflict(plist_path, install_dir)
    existed = os.path.exists(plist_path)
    backup_bytes: Optional[bytes] = None
    if existed:
        try:
            with open(plist_path, "rb") as fh:
                backup_bytes = fh.read()
        except OSError:
            backup_bytes = None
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

    os.makedirs(os.path.dirname(plist_path), exist_ok=True)
    plist_bytes = render_launchd_plist(label, install_dir, python_bin, port, service_path, home)
    atomic_write(plist_path, plist_bytes.decode("utf-8"), mode=0o644)

    boot = subprocess.run(
        ["launchctl", "bootstrap", domain, plist_path],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if boot.returncode != 0:
        if existed and backup_bytes is not None:
            try:
                atomic_write(plist_path, backup_bytes.decode("utf-8"), mode=0o644)
                subprocess.run(
                    ["launchctl", "bootstrap", domain, plist_path],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                subprocess.run(
                    ["launchctl", "kickstart", "-k", service_target],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            except (OSError, UnicodeDecodeError, subprocess.SubprocessError):
                pass
        elif not existed:
            try:
                os.unlink(plist_path)
            except OSError:
                pass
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
    return plist_path, existed, backup_bytes


def stop_launchd(
    install_dir: str, label: str, timeout: float = STOP_TIMEOUT_SEC, home: Optional[str] = None
) -> bool:
    plist_path = launchd_plist_path(label, home=home)
    if not _launchd_belongs_to(plist_path, install_dir):
        return False
    service_target = "%s/%s" % (_launchd_domain(), validate_label(label))
    done = subprocess.run(
        ["launchctl", "bootout", service_target],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    released = _wait_lock_released(install_dir, timeout=timeout)
    return released or done.returncode == 0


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
    if existed_before and backup_bytes is not None:
        domain = _launchd_domain()
        service_target = "%s/%s" % (domain, validate_label(label))
        try:
            atomic_write(plist_path, backup_bytes.decode("utf-8"), mode=0o644)
            subprocess.run(
                ["launchctl", "bootstrap", domain, plist_path],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
            subprocess.run(
                ["launchctl", "kickstart", "-k", service_target],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, UnicodeDecodeError, subprocess.SubprocessError):
            pass
    elif not existed_before and os.path.exists(plist_path):
        try:
            os.unlink(plist_path)
        except OSError:
            pass


def remove_launchd(install_dir: str, label: str, home: Optional[str] = None) -> bool:
    plist_path = launchd_plist_path(label, home=home)
    if not _launchd_belongs_to(plist_path, install_dir):
        return False
    stop_launchd(install_dir, label, home=home)
    if os.path.isfile(plist_path):
        try:
            os.unlink(plist_path)
            return True
        except OSError:
            pass
    return False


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
) -> str:
    """Build systemd user unit text with NO API key or secret values."""
    exec_start = "%s %s" % (
        _systemd_quote(python_bin),
        _systemd_quote(os.path.join(install_dir, "paihuo.py")),
    )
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


def _systemd_workdir(unit_path: str) -> Optional[str]:
    if not os.path.isfile(unit_path):
        return None
    try:
        with open(unit_path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("WorkingDirectory="):
            raw = stripped.split("=", 1)[1].strip()
            if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
                raw = raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            raw = raw.replace("%%", "%")
            if raw:
                return raw
    return None


def _systemd_belongs_to(unit_path: str, install_dir: str) -> bool:
    existing_dir = _systemd_workdir(unit_path)
    if not existing_dir:
        return False
    return os.path.realpath(existing_dir) == os.path.realpath(install_dir)


def check_systemd_conflict(unit_path: str, install_dir: str) -> None:
    existing_dir = _systemd_workdir(unit_path)
    if existing_dir and os.path.realpath(existing_dir) != os.path.realpath(install_dir):
        raise CliError(
            "systemd 服务 %s 已指向其他目录（%s），不会覆盖它。" % (os.path.basename(unit_path), existing_dir),
            hints=[
                "换一个服务名和端口安装，例如：--label %s-2 --port %d" % (DEFAULT_LINUX_SERVICE, DEFAULT_PORT + 1),
                "或先手动停用旧服务后再重试。",
            ],
            code="service_conflict",
            extra={"service_path": unit_path, "existing_dir": existing_dir},
        )


def _systemd_journal_tail(label: str, limit: int = 20) -> List[str]:
    journal = shutil.which("journalctl")
    if not journal:
        return []
    try:
        done = subprocess.run(
            [journal, "--user", "-u", "%s.service" % validate_label(label), "-n", str(limit), "--no-pager"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return [line for line in done.stdout.splitlines() if line.strip()][-limit:]
    except (OSError, subprocess.SubprocessError):
        return []


def _restore_systemd_unit(unit_path: str, label: str, existed: bool, backup_text: Optional[str]) -> None:
    unit_name = "%s.service" % validate_label(label)
    if existed and backup_text is not None:
        try:
            atomic_write(unit_path, backup_text, mode=0o644)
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
) -> Tuple[str, bool, Optional[str]]:
    unit_path = systemd_unit_path(label, home=home)
    check_systemd_conflict(unit_path, install_dir)
    existed = os.path.exists(unit_path)
    backup_text: Optional[str] = None
    if existed:
        try:
            with open(unit_path, "r", encoding="utf-8", errors="replace") as fh:
                backup_text = fh.read()
        except OSError:
            backup_text = None
    unit_text = render_systemd_unit(label, install_dir, python_bin, port, service_path)
    atomic_write(unit_path, unit_text, mode=0o644)

    reload_res = subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if reload_res.returncode != 0:
        _restore_systemd_unit(unit_path, label, existed, backup_text)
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
        _restore_systemd_unit(unit_path, label, existed, backup_text)
        raise CliError(
            "无法启动 systemd 用户服务（%s）。" % label,
            detail=(enable_res.stderr or enable_res.stdout).strip(),
            hints=["可以加上 --no-service 改用普通后台进程模式启动。"],
            code="service_register_failed",
            extra={"existed": True} if existed else None,
        )
    return unit_path, existed, backup_text


def stop_systemd(
    install_dir: str, label: str, timeout: float = STOP_TIMEOUT_SEC, home: Optional[str] = None
) -> bool:
    unit_path = systemd_unit_path(label, home=home)
    if not _systemd_belongs_to(unit_path, install_dir):
        return False
    done = subprocess.run(
        ["systemctl", "--user", "stop", "%s.service" % validate_label(label)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    released = _wait_lock_released(install_dir, timeout=timeout)
    return released or done.returncode == 0


def rollback_systemd(
    install_dir: str,
    label: str,
    unit_path: str,
    existed_before: bool,
    backup_text: Optional[str] = None,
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
    _restore_systemd_unit(unit_path, label, existed_before, backup_text)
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
    removed = False
    if os.path.isfile(unit_path):
        try:
            os.unlink(unit_path)
            removed = True
        except OSError:
            pass
    if removed:
        subprocess.run(
            ["systemctl", "--user", "daemon-reload"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
    return removed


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


def start_background(
    install_dir: str,
    python_bin: str,
    port: int,
    service_path: str,
) -> subprocess.Popen:
    paihuo_py = os.path.join(install_dir, "paihuo.py")
    stdout_path = os.path.join(install_dir, "stdout.log")
    stderr_path = os.path.join(install_dir, "stderr.log")
    env = dict(os.environ)
    env["PATH"] = service_path
    env["PAIHUO_PORT"] = str(validate_port(port))
    with open_private(stdout_path, os.O_APPEND) as out_fh, open_private(stderr_path, os.O_APPEND) as err_fh:
        proc = subprocess.Popen(
            [python_bin, paihuo_py],
            cwd=install_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out_fh,
            stderr=err_fh,
            start_new_session=True,
        )
    atomic_write(pid_file_path(install_dir), "%d\n" % proc.pid, mode=0o600)
    return proc


def stop_background(
    install_dir: str, timeout: float = STOP_TIMEOUT_SEC, proc: Optional[subprocess.Popen] = None
) -> bool:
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
        lock_held = is_lock_held(install_dir)
        if lock_held and pid is not None and pid_looks_like_paihuo(pid, install_dir):
            try:
                os.kill(pid, signal.SIGTERM)
                stopped = True
            except ProcessLookupError:
                stopped = True
            except OSError:
                pass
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
        "key_error": key_err,
        "owned": owned,
    }


def wait_until_healthy(
    install_dir: str,
    port: int,
    proc: Optional[subprocess.Popen] = None,
    timeout: float = HEALTH_TIMEOUT_SEC,
    extra_log_fn=None,
) -> Tuple[Dict[str, object], Dict[str, object]]:
    deadline = time.monotonic() + timeout
    last_auth_status: Optional[int] = None
    while True:
        if proc is not None and proc.poll() is not None:
            reason, hints, tail = diagnose_stderr(install_dir, port)
            detail = "\n".join(tail[-5:]) if tail else ""
            raise CliError(reason, hints=hints, detail=detail, code="health_failed")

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
    reason, hints, tail = diagnose_stderr(install_dir, port, extra_lines=extra)
    if last_auth_status is not None and last_auth_status != 200:
        reason = "服务已启动，但鉴权接口 /targets 返回异常状态码 %d。" % last_auth_status
    detail = "\n".join(tail[-5:]) if tail else ""
    raise CliError(reason, hints=hints, detail=detail, code="health_failed")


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
        ("grokbot", "GrokBot"),
        ("gemini", "GeminiWeb"),
        ("doubao", "Doubao"),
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
) -> Tuple[str, Optional[str], Dict[str, object], List[str]]:
    mode, fallback_note = choose_service_mode(no_service=no_service)
    home = default_home()
    service_path = build_service_path(home=home)
    check_port_available_for_start(install_dir, port)
    targets_payload: Dict[str, object] = {}

    if mode == "launchd":
        try:
            plist_path, existed, backup_bytes = start_launchd(install_dir, label, python_bin, port, service_path, home)
        except CliError as exc:
            if exc.code != "service_register_failed" or (exc.extra or {}).get("existed"):
                raise
            mode = "background"
            fallback_note = "macOS launchd 注册受限，已自动改用后台进程启动（重启电脑后运行 paihuo start 即可）。"
        else:
            try:
                health, targets_payload = wait_until_healthy(install_dir, port)
            except Exception:
                rollback_launchd(install_dir, label, plist_path, existed, backup_bytes=backup_bytes, home=home)
                raise
    elif mode == "systemd":
        try:
            unit_path, existed, backup_text = start_systemd(install_dir, label, python_bin, port, service_path, home)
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
                    extra_log_fn=lambda: _systemd_journal_tail(label),
                )
            except Exception:
                rollback_systemd(install_dir, label, unit_path, existed, backup_text=backup_text)
                raise

    if mode == "background":
        proc = start_background(install_dir, python_bin, port, service_path)
        try:
            health, targets_payload = wait_until_healthy(install_dir, port, proc=proc)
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
        },
    )
    return mode, fallback_note, health, extract_target_ids(targets_payload)


def _stop_current(install_dir: str, explicit_label: Optional[str] = None) -> List[str]:
    meta = read_service_meta(install_dir)
    label = effective_label(install_dir, explicit_label=explicit_label)
    mode = str(meta.get("mode") or "")
    stopped_notes: List[str] = []

    if mode == "launchd" or (not mode and platform.system() == "Darwin" and shutil.which("launchctl")):
        if _launchd_belongs_to(launchd_plist_path(label), install_dir):
            stop_launchd(install_dir, label)
            stopped_notes.append("launchd")
    elif mode == "systemd" or (not mode and platform.system() == "Linux" and shutil.which("systemctl")):
        if _systemd_belongs_to(systemd_unit_path(label), install_dir):
            stop_systemd(install_dir, label)
            stopped_notes.append("systemd")

    if is_lock_held(install_dir) or os.path.isfile(pid_file_path(install_dir)):
        stop_background(install_dir)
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


def cmd_setup(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    port = effective_port(install_dir, args.port)
    label = effective_label(install_dir, explicit_label=args.label)
    bin_dir = os.path.abspath(os.path.expanduser(args.bin_dir)) if args.bin_dir else default_bin_dir()
    python_bin = default_python_bin()

    # Pre-flight port check BEFORE touching wrapper, shell rc, configs, or stopping a running service.
    running_here = is_lock_held(install_dir)
    if not args.no_start:
        if not running_here:
            check_port_available_for_start(install_dir, port)
        else:
            prev_port = read_service_meta(install_dir).get("port")
            if prev_port is not None and prev_port != port:
                check_port_available_for_start(install_dir, port, allow_owned=False)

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
        say("  [!] 未检测到 claude/codex/dsh/grok/opencode，已配置 mock 目标用于自检")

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
    mode, fallback_note, health, target_ids = _start_and_verify(
        install_dir,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=wrapper_path,
        no_service=args.no_service,
    )
    if fallback_note:
        say("  [!] " + fallback_note)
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
                "detected_clis": cli_names,
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": target_ids,
                "island": health.get("island"),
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
                    "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                    "target_ids": probe["target_ids"],
                    "island": health.get("island"),
                }
            )
            return 0
        say("[OK] paihuo 已在运行中：http://127.0.0.1:%d" % port)
        return 0

    if is_lock_held(install_dir):
        old_port = meta.get("port")
        raise CliError(
            "当前目录的 paihuo 已在运行（端口 %s）。" % (old_port if old_port else "未知"),
            hints=["如需重启或更换端口，请先运行 paihuo stop，再执行 paihuo start --port %d。" % port],
            code="already_running",
            extra={"port": old_port},
        )

    mode, fallback_note, health, target_ids = _start_and_verify(
        install_dir,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=bin_path,
        no_service=args.no_service,
    )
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
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": target_ids,
                "island": health.get("island"),
            }
        )
        return 0
    if fallback_note:
        say("[!] " + fallback_note)
    say("[OK] paihuo 已启动：http://127.0.0.1:%d（%s）" % (port, _mode_label(mode)))
    say("     已就绪目标：%s" % _format_target_ids_line(target_ids, health))
    return 0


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
    _stop_current(install_dir, explicit_label=label)
    if is_lock_held(install_dir):
        raise CliError(
            "旧服务进程仍未退出，无法重启。",
            hints=["请运行 paihuo status 或 paihuo logs 查看原因。"],
            code="stop_failed",
        )

    mode, fallback_note, health, target_ids = _start_and_verify(
        install_dir,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=bin_path,
        no_service=args.no_service,
    )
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
                "targets": health.get("targets") if isinstance(health.get("targets"), dict) else {},
                "target_ids": target_ids,
                "island": health.get("island"),
            }
        )
        return 0
    if fallback_note:
        say("[!] " + fallback_note)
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
        if JSON_MODE:
            emit_json(
                {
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
                    "island": health.get("island"),
                }
            )
            return 0
        say("[OK] 运行中：http://127.0.0.1:%d" % port)
        say("     MCP 地址：http://127.0.0.1:%d/mcp" % port)
        if mode:
            say("     服务模式：%s" % _mode_label(mode))
        say("     已就绪目标：%s" % _format_target_ids_line(probe["target_ids"], health))  # type: ignore[arg-type]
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
        health = probe["health"] or {}
        answered = probe["targets"] is not None
        ok("service", "服务运行正常，/health %s" % ("与 /targets 鉴权均通过" if answered else "和密钥检查通过"))
        say("     目标：%s" % _format_target_ids_line(target_ids, health))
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
        warn("clis", "未检测到 claude/codex/dsh/grok/opencode（不影响 mock 自检；安装后运行 paihuo init --refresh）")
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

    if JSON_MODE:
        emit_json(
            {
                "ok": failures == 0,
                "command": "doctor",
                "install_dir": install_dir,
                "port": port,
                "failures": failures,
                "checks": checks,
                "target_ids": target_ids,
                "detected_clis": cli_names,
                "in_path": in_path,
            }
        )
        return 1 if failures else 0

    say("")
    if failures:
        say("体检完成：发现 %d 项需要处理的问题（见上方 [X]）。" % failures)
        return 1
    say("体检完成：未发现阻塞问题。")
    return 0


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
    if platform.system() == "Darwin" and shutil.which("launchctl"):
        if remove_launchd(install_dir, label):
            removed_service = True
            say("[OK] 已移除 launchd 服务：%s" % label)
    if platform.system() == "Linux" and shutil.which("systemctl"):
        if remove_systemd(install_dir, label):
            removed_service = True
            say("[OK] 已移除 systemd 用户服务：%s" % label)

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
    if JSON_MODE:
        emit_json(
            {
                "ok": True,
                "command": "uninstall",
                "install_dir": install_dir,
                "removed_service": removed_service,
                "removed_wrappers": removed_wrapper_paths,
                "cleaned_rc_files": cleaned_rc,
                "purged": purged,
            }
        )
    return 0


def cmd_check_plugin(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    python_bin = default_python_bin()
    cmd = [python_bin, os.path.join(install_dir, "paihuo.py"), "--check-plugin"] + list(args.plugin_args)
    done = subprocess.run(cmd, cwd=install_dir)
    return done.returncode


def cmd_serve(args: argparse.Namespace) -> int:
    install_dir = resolve_dir(args.dir)
    _require_paihuo_py(install_dir)
    port = effective_port(install_dir, args.port)
    python_bin = default_python_bin()
    env = dict(os.environ)
    env["PAIHUO_PORT"] = str(port)
    env["PATH"] = build_service_path()
    try:
        done = subprocess.run([python_bin, os.path.join(install_dir, "paihuo.py")], cwd=install_dir, env=env)
        return done.returncode
    except KeyboardInterrupt:
        return 0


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
    p_check.add_argument("plugin_args", nargs=argparse.REMAINDER)
    p_check.set_defaults(func=cmd_check_plugin)

    p_serve = sub.add_parser("serve", add_help=False, allow_abbrev=False)
    p_serve.add_argument("--dir")
    p_serve.add_argument("--port")
    p_serve.add_argument("-h", "--help", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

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
            return 1
        except KeyboardInterrupt:
            if JSON_MODE:
                emit_json({"ok": False, "command": cmd_name, "code": "cancelled", "message": "操作已取消。", "hints": []})
            else:
                err_say("操作已取消。")
            return 130
        except Exception as exc:
            if verbose:
                raise
            if JSON_MODE:
                emit_json(
                    {
                        "ok": False,
                        "command": cmd_name,
                        "code": "unexpected_error",
                        "message": str(exc),
                        "hints": ["运行 paihuo doctor --json 排查；如需堆栈请加 --verbose。"],
                    }
                )
            else:
                err_say("[失败] 发生未预期错误：%s" % exc)
                err_say("建议：运行 paihuo doctor 排查；如需完整堆栈请加 --verbose。")
            return 1
    finally:
        JSON_MODE = prev_json_mode


if __name__ == "__main__":
    raise SystemExit(main())
