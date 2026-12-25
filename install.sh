#!/usr/bin/env bash
set -euo pipefail

JSON_MODE=0

is_truthy() {
  case "${1:-}" in
    1|true|TRUE|True|yes|YES|Yes) return 0 ;;
    *) return 1 ;;
  esac
}

if is_truthy "${PAIHUO_JSON:-}"; then
  JSON_MODE=1
fi

say() {
  if [ "$JSON_MODE" -eq 0 ]; then
    printf '%s\n' "$*"
  fi
}

ok() {
  if [ "$JSON_MODE" -eq 0 ]; then
    printf '[OK] %s\n' "$*"
  fi
}

warn() {
  if [ "$JSON_MODE" -eq 0 ]; then
    printf '[!] %s\n' "$*" >&2
  fi
}

json_escape() {
  local s="${1-}"
  local out=""
  local i=0
  local len=${#s}
  local ch=""
  local code=0
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"
  s="${s//$'\r'/\\r}"
  s="${s//$'\t'/\\t}"
  len=${#s}
  # Escape remaining ASCII control characters (< 0x20) without requiring Python.
  case "$s" in
    *$'\x01'*|*$'\x02'*|*$'\x03'*|*$'\x04'*|*$'\x05'*|*$'\x06'*|*$'\x07'*|*$'\x08'*|*$'\x0b'*|*$'\x0c'*|*$'\x0e'*|*$'\x0f'*|*$'\x10'*|*$'\x11'*|*$'\x12'*|*$'\x13'*|*$'\x14'*|*$'\x15'*|*$'\x16'*|*$'\x17'*|*$'\x18'*|*$'\x19'*|*$'\x1a'*|*$'\x1b'*|*$'\x1c'*|*$'\x1d'*|*$'\x1e'*|*$'\x1f'*)
      while [ "$i" -lt "$len" ]; do
        ch="${s:$i:1}"
        printf -v code '%d' "'$ch" 2>/dev/null || code=32
        if [ "$code" -ge 0 ] && [ "$code" -lt 32 ]; then
          printf -v ch '\\u%04x' "$code"
        fi
        out="${out}${ch}"
        i=$((i + 1))
      done
      printf '%s' "$out"
      return 0
      ;;
  esac
  printf '%s' "$s"
}

die_code() {
  local err_code="$1"
  local msg="$2"
  shift 2 || true
  if [ "$JSON_MODE" -eq 1 ]; then
    local hints_json=""
    local sep=""
    local hint=""
    for hint in "$@"; do
      hints_json="${hints_json}${sep}\"$(json_escape "$hint")\""
      sep=","
    done
    printf '{"ok":false,"command":"install","code":"%s","message":"%s","hints":[%s]}\n' \
      "$(json_escape "$err_code")" \
      "$(json_escape "$msg")" \
      "$hints_json"
    exit 1
  fi
  printf '[失败] %s\n' "$msg" >&2
  if [ "$#" -gt 0 ]; then
    printf '建议：\n' >&2
    for hint in "$@"; do
      printf '  - %s\n' "$hint" >&2
    done
  fi
  exit 1
}

show_help() {
  cat <<'EOF'
paihuo 一键安装脚本

用法：
  curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash
  curl -fsSL https://raw.githubusercontent.com/Igloo302/paihuo/main/install.sh | bash -s -- --json
  或本地源码目录中运行：bash install.sh [选项]

选项：
  --dir PATH         安装与数据目录（默认 ~/.paihuo，环境变量 PAIHUO_HOME）
  --port PORT        监听端口（默认 8977，环境变量 PAIHUO_PORT）
  --bin-dir PATH     命令行入口目录（默认 ~/.local/bin，环境变量 PAIHUO_BIN_DIR）
  --label NAME       launchd/systemd 服务名（环境变量 PAIHUO_SERVICE_LABEL）
  --ref REF          从 GitHub 下载的分支、标签或提交（默认 main，环境变量 PAIHUO_REF）
  --from PATH        直接从本地目录复制源码（环境变量 PAIHUO_SOURCE）
  --no-start         只安装和初始化配置，不启动服务
  --no-service       不注册开机自启，改为后台进程启动
  --no-path-edit     不修改 ~/.zshrc 或 ~/.bashrc
  --refresh-targets  升级时把新检测到的 CLI 工具追加进 cli-targets.json
  --json             输出单行 JSON 结果，适合 AI Agent 或脚本调用（环境变量 PAIHUO_JSON=1）
  -h, --help         显示本帮助
EOF
}

validate_port() {
  local raw="$1"
  case "$raw" in
    ''|*[!0-9]*)
      die_code invalid_port "端口号无效：${raw}（必须是 1 到 65535 之间的整数）。" \
        "请改用例如 --port 8977 或 --port 8978。"
      ;;
  esac
  if [ "${#raw}" -gt 5 ] || [ "$raw" -lt 1 ] || [ "$raw" -gt 65535 ]; then
    die_code invalid_port "端口号超出范围：${raw}（必须是 1 到 65535 之间的整数）。" \
      "请改用例如 --port 8977 或 --port 8978。"
  fi
}

check_python_version() {
  local bin="$1"
  "$bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' </dev/null >/dev/null 2>&1
}

python_version_str() {
  local bin="$1"
  "$bin" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' </dev/null 2>/dev/null || printf '未知'
}

resolve_path_bin() {
  local candidate="$1"
  if [ -z "$candidate" ]; then
    return 1
  fi
  if [ -f "$candidate" ] && [ -x "$candidate" ]; then
    printf '%s\n' "$candidate"
    return 0
  fi
  command -v "$candidate" 2>/dev/null
}

FOUND_PYTHON=""

find_python() {
  local os_name="$1"
  local explicit="${PAIHUO_PYTHON:-}"
  FOUND_PYTHON=""
  if [ -n "$explicit" ]; then
    local resolved=""
    resolved="$(resolve_path_bin "$explicit" || true)"
    if [ -z "$resolved" ]; then
      die_code python_missing "找不到指定的 Python 解释器：${explicit}" \
        "请取消 PAIHUO_PYTHON 环境变量，或指定可用的 Python 3.9+ 路径。"
    fi
    if ! check_python_version "$resolved"; then
      die_code python_too_old "指定的 Python 版本过低（${resolved}：$(python_version_str "$resolved")），需要 Python 3.9 及以上。" \
        "macOS 可运行 brew install python；Ubuntu/Debian 可运行 sudo apt install python3。"
    fi
    FOUND_PYTHON="$resolved"
    return 0
  fi

  local candidates=()
  local item=""
  for item in /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if [ -x "$item" ]; then
      candidates+=("$item")
    fi
  done
  for item in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9; do
    local found=""
    found="$(command -v "$item" 2>/dev/null || true)"
    if [ -n "$found" ]; then
      # On macOS, /usr/bin/python3 can be an unusable stub before Xcode Command Line Tools are installed.
      if [ "$os_name" = "Darwin" ] && [ "$found" = "/usr/bin/python3" ]; then
        if ! xcode-select -p </dev/null >/dev/null 2>&1; then
          continue
        fi
      fi
      candidates+=("$found")
    fi
  done
  if [ "$os_name" = "Darwin" ] && [ -x /usr/bin/python3 ] && xcode-select -p </dev/null >/dev/null 2>&1; then
    candidates+=("/usr/bin/python3")
  elif [ "$os_name" != "Darwin" ] && [ -x /usr/bin/python3 ]; then
    candidates+=("/usr/bin/python3")
  fi

  local seen_version=""
  local cand=""
  for cand in "${candidates[@]+"${candidates[@]}"}"; do
    if [ ! -f "$cand" ] || [ ! -x "$cand" ]; then
      continue
    fi
    if check_python_version "$cand"; then
      FOUND_PYTHON="$cand"
      return 0
    fi
    if [ -z "$seen_version" ]; then
      seen_version="${cand} ($(python_version_str "$cand"))"
    fi
  done

  if [ "$os_name" = "Darwin" ]; then
    if [ -n "$seen_version" ]; then
      die_code python_too_old "当前 Python 版本过低：${seen_version}，需要 Python 3.9 及以上。" \
        "请安装新版 Python：brew install python（或 xcode-select --install）。" \
        "安装完成后重新执行本安装命令即可。"
    fi
    die_code python_missing "未找到可用的 Python 3.9 及以上环境。" \
      "请先运行 xcode-select --install 或 brew install python 安装 Python。" \
      "安装完成后重新执行本安装命令即可。"
  else
    if [ -n "$seen_version" ]; then
      die_code python_too_old "当前 Python 版本过低：${seen_version}，需要 Python 3.9 及以上。" \
        "Ubuntu/Debian：sudo apt update && sudo apt install -y python3" \
        "Fedora/RHEL：sudo dnf install -y python3"
    fi
    die_code python_missing "未找到可用的 Python 3.9 及以上环境。" \
      "Ubuntu/Debian：sudo apt update && sudo apt install -y python3" \
      "Fedora/RHEL：sudo dnf install -y python3"
  fi
}

copy_dist_files() {
  local src_dir="$1"
  local dst_dir="$2"
  mkdir -p "$dst_dir"

  if [ ! -f "$src_dir/paihuo.py" ] || [ ! -f "$src_dir/paihuo_cli.py" ]; then
    die_code invalid_source "源码目录不完整（缺少 paihuo.py 或 paihuo_cli.py）：${src_dir}" \
      "请确认安装源有效，或尝试 git clone 后再运行 bash install.sh。"
  fi

  local f=""
  for f in "$src_dir"/*.py; do
    [ -f "$f" ] || continue
    local base=""
    base="$(basename "$f")"
    case "$base" in
      test_*.py) continue ;;
    esac
    cp -f "$f" "$dst_dir/$base"
  done

  if [ -f "$src_dir/install.sh" ]; then
    cp -f "$src_dir/install.sh" "$dst_dir/install.sh"
  fi

  for f in "$src_dir"/*.example.json; do
    [ -f "$f" ] || continue
    cp -f "$f" "$dst_dir/$(basename "$f")"
  done

  for f in README.md LICENSE AGENTS.md; do
    if [ -f "$src_dir/$f" ]; then
      cp -f "$src_dir/$f" "$dst_dir/$f"
    fi
  done

  local d=""
  for d in examples skills docs; do
    if [ -d "$src_dir/$d" ]; then
      rm -rf "$dst_dir/$d"
      cp -R "$src_dir/$d" "$dst_dir/$d"
    fi
  done

  # 这三个目标现在是插件：旧版本装下的模块不再使用。登录信息的目录不动。
  local moved=0
  for f in grokbot_desktop.py gemini_web.py gemini_web_images.py doubao_desktop.py; do
    if [ -f "$dst_dir/$f" ] && [ ! -f "$src_dir/$f" ]; then
      rm -f "$dst_dir/$f"
      moved=1
    fi
  done
  if [ "$moved" -eq 1 ]; then
    say "grokbot:desktop、gemini:web、doubao:desktop 现在是插件，不再随 paihuo 安装。要继续用，请看 https://github.com/Igloo302/paihuo/tree/main/experimental"
  fi

  chmod +x "$dst_dir/paihuo.py" "$dst_dir/paihuo_cli.py"
  if [ -f "$dst_dir/install.sh" ]; then
    chmod +x "$dst_dir/install.sh"
  fi
}

TMP_DIR=""

cleanup() {
  if [ -n "${TMP_DIR:-}" ] && [ -d "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR"
  fi
}

main() {
  local install_dir="${PAIHUO_HOME:-$HOME/.paihuo}"
  local port="${PAIHUO_PORT:-}"
  local bin_dir="${PAIHUO_BIN_DIR:-$HOME/.local/bin}"
  local ref="${PAIHUO_REF:-main}"
  local repo="${PAIHUO_REPO:-Igloo302/paihuo}"
  local source_dir="${PAIHUO_SOURCE:-}"
  local tarball_url="${PAIHUO_TARBALL_URL:-}"
  local label="${PAIHUO_SERVICE_LABEL:-}"
  local no_start=0
  local no_service=0
  local no_path_edit=0
  local refresh_targets=0

  # Pre-scan --json so flag parsing errors also emit valid JSON.
  local arg=""
  for arg in "$@"; do
    if [ "$arg" = "--json" ]; then
      JSON_MODE=1
    fi
  done

  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dir)
        [ "$#" -ge 2 ] || die_code invalid_args "--dir 缺少路径参数。"
        install_dir="$2"
        shift 2
        ;;
      --port)
        [ "$#" -ge 2 ] || die_code invalid_args "--port 缺少端口号参数。"
        port="$2"
        shift 2
        ;;
      --bin-dir)
        [ "$#" -ge 2 ] || die_code invalid_args "--bin-dir 缺少目录参数。"
        bin_dir="$2"
        shift 2
        ;;
      --ref)
        [ "$#" -ge 2 ] || die_code invalid_args "--ref 缺少分支、标签或提交参数。"
        ref="$2"
        shift 2
        ;;
      --from)
        [ "$#" -ge 2 ] || die_code invalid_args "--from 缺少本地源码目录参数。"
        source_dir="$2"
        shift 2
        ;;
      --label)
        [ "$#" -ge 2 ] || die_code invalid_args "--label 缺少服务名参数。"
        label="$2"
        shift 2
        ;;
      --no-start)
        no_start=1
        shift
        ;;
      --no-service)
        no_service=1
        shift
        ;;
      --no-path-edit)
        no_path_edit=1
        shift
        ;;
      --refresh-targets)
        refresh_targets=1
        shift
        ;;
      --json)
        JSON_MODE=1
        shift
        ;;
      -h|--help)
        show_help
        exit 0
        ;;
      *)
        die_code invalid_args "无法识别的参数：$1" "运行 bash install.sh --help 查看可用选项。"
        ;;
    esac
  done

  local os_name=""
  os_name="$(uname -s 2>/dev/null || printf 'unknown')"
  case "$os_name" in
    Darwin|Linux) ;;
    MINGW*|MSYS*|CYGWIN*)
      die_code unsupported_os "暂不支持原生 Windows 环境。" \
        "请先安装 WSL2（Ubuntu），在 WSL2 终端中重新运行本安装命令。"
      ;;
    *)
      die_code unsupported_os "暂不支持当前操作系统：${os_name}。" \
        "paihuo 目前支持 macOS 和 Linux（Windows 请使用 WSL2）。"
      ;;
  esac

  if [ -n "$port" ]; then
    validate_port "$port"
  fi

  local python_bin=""
  find_python "$os_name"
  python_bin="$FOUND_PYTHON"
  ok "检测到 Python：${python_bin} ($(python_version_str "$python_bin"))"

  trap cleanup EXIT
  trap 'cleanup; exit 130' INT
  trap 'cleanup; exit 143' TERM

  local resolved_source=""
  if [ -n "$source_dir" ]; then
    if [ ! -d "$source_dir" ]; then
      die_code source_missing "指定的本地源码目录不存在：${source_dir}"
    fi
    resolved_source="$source_dir"
    ok "使用本地源码目录：${resolved_source}"
  elif [ -z "$tarball_url" ] && [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    local script_dir=""
    script_dir="$(cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
    if [ -f "$script_dir/paihuo.py" ] && [ -f "$script_dir/paihuo_cli.py" ]; then
      resolved_source="$script_dir"
      ok "使用当前目录源码：${resolved_source}"
    fi
  fi

  if [ -z "$resolved_source" ]; then
    command -v curl >/dev/null 2>&1 || die_code missing_dependency "未找到 curl 命令，无法下载源码。" \
      "请先安装 curl，或手动 git clone 后运行 bash install.sh。"
    command -v tar >/dev/null 2>&1 || die_code missing_dependency "未找到 tar 命令，无法解压源码。" \
      "请先安装 tar，或手动 git clone 后运行 bash install.sh。"

    if [ -z "$tarball_url" ]; then
      tarball_url="https://github.com/${repo}/archive/${ref}.tar.gz"
    fi

    TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/paihuo-install.XXXXXX")"
    local archive="${TMP_DIR}/paihuo.tar.gz"
    local extract_dir="${TMP_DIR}/extract"
    mkdir -p "$extract_dir"

    say "正在下载 paihuo 安装包：${tarball_url}"
    if ! curl -fsSL --connect-timeout 15 --max-time 120 --retry 2 "$tarball_url" -o "$archive" </dev/null; then
      die_code download_failed "下载安装包失败：${tarball_url}" \
        "请检查网络连接或代理设置（如 https_proxy）。" \
        "也可以手动下载源码后执行：git clone https://github.com/${repo}.git && cd paihuo && bash install.sh"
    fi

    if ! tar -xzf "$archive" -C "$extract_dir"; then
      die_code extract_failed "解压安装包失败（下载的文件可能不完整）。" \
        "请重新运行安装命令，或改用 git clone 后运行 bash install.sh。"
    fi

    local first_dir=""
    if [ -f "$extract_dir/paihuo.py" ] && [ -f "$extract_dir/paihuo_cli.py" ]; then
      resolved_source="$extract_dir"
    else
      first_dir="$(find "$extract_dir" -mindepth 1 -maxdepth 1 -type d | head -n 1 || true)"
      if [ -n "$first_dir" ] && [ -f "$first_dir/paihuo.py" ] && [ -f "$first_dir/paihuo_cli.py" ]; then
        resolved_source="$first_dir"
      else
        die_code invalid_source "安装包内容异常，未找到 paihuo.py 和 paihuo_cli.py。" \
          "请确认地址有效，或改用 git clone 后运行 bash install.sh。"
      fi
    fi
  fi

  local abs_src=""
  abs_src="$(cd -- "$resolved_source" && pwd -P)"
  if ! mkdir -p "$install_dir" 2>/dev/null; then
    die_code permission_denied "无法创建或写入安装目录：${install_dir}" \
      "请确认当前用户对该目录有写入权限，或使用 --dir 指定其他目录。"
  fi
  local abs_dst=""
  abs_dst="$(cd -- "$install_dir" && pwd -P)"
  if [ ! -w "$abs_dst" ]; then
    die_code permission_denied "没有写入安装目录的权限：${abs_dst}" \
      "请确认目录归当前用户所有且可写，或使用 --dir 指定其他目录。"
  fi

  if [ "$abs_src" != "$abs_dst" ]; then
    say "正在安装文件到：${abs_dst}"
    copy_dist_files "$abs_src" "$abs_dst"
  else
    ok "源码已在目标目录中，保留全部现有文件：${abs_dst}"
  fi

  local setup_args=(setup --dir "$abs_dst" --bin-dir "$bin_dir")
  if [ -n "$port" ]; then
    setup_args+=(--port "$port")
  fi
  if [ -n "$label" ]; then
    setup_args+=(--label "$label")
  fi
  if [ "$no_start" -eq 1 ]; then
    setup_args+=(--no-start)
  fi
  if [ "$no_service" -eq 1 ]; then
    setup_args+=(--no-service)
  fi
  if [ "$no_path_edit" -eq 1 ]; then
    setup_args+=(--no-path-edit)
  fi
  if [ "$refresh_targets" -eq 1 ]; then
    setup_args+=(--refresh-targets)
  fi
  if [ "$JSON_MODE" -eq 1 ]; then
    setup_args+=(--json)
  fi

  "$python_bin" "$abs_dst/paihuo_cli.py" "${setup_args[@]}"
}

main "$@"
