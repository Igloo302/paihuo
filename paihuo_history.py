"""Read-only dispatch history and stats (HTTP client)."""

from __future__ import annotations

import argparse
import os
import sys
from urllib.parse import urlencode

import paihuo_cli as cli
from paihuo_tasks import Service, outdated


def usage_error(command, message):
    return cli.CliError(
        message, ("用法：" + USAGE[command],), code="invalid_args"
    )

USAGE = {
    "history": "paihuo history [-n 数量] [--since 时间] [--until 时间] [--target 目标] [--json]",
    "stats": "paihuo stats [--since 时间] [--until 时间] [--target 目标] [--json]",
}
HELP_TEXT = """运行记录与压缩率统计（服务要先在运行：paihuo start）

用法：
  %s

选项：
  -n 数量           history 显示几条，默认 20
  --since 时间      UTC 时间戳，例如 2026-01-01T00:00:00Z
  --until 时间      UTC 时间戳
  --target 目标     只看某一个目标，例如 cli:codex
  --json            输出单行 JSON
""" % ("\n  ".join(USAGE.values()),)


def _range_fields(args, command):
    fields = {}
    if getattr(args, "n", None) is not None:
        fields["limit"] = args.n
    for name in ("since", "until"):
        value = getattr(args, name, None)
        if value:
            fields[name] = value
    target = getattr(args, "target", None)
    if target is not None:
        if not isinstance(target, str) or not target.strip():
            raise usage_error(command, "target 必须为非空字符串。")
        fields["target"] = target.strip()
    return fields


def _query(args, command) -> str:
    return urlencode(_range_fields(args, command))


def cmd_history(args):
    if args.words:
        raise usage_error("history", "history 后面不用写别的。")
    if args.n < 1:
        raise usage_error("history", "-n 要从 1 起。")
    service = Service()
    try:
        status, payload = service.ask("GET", "/history?" + _query(args, "history"))
    except cli.CliError as exc:
        if exc.code == "refused" and exc.extra.get("http_status") == 404:
            raise outdated() from exc
        raise
    if status != 200:
        raise cli.CliError(
            "paihuo 没有返回运行记录。",
            [],
            str(payload.get("error") or ""),
            "refused",
            {"http_status": status},
        )
    if cli.JSON_MODE:
        cli.emit_json(
            {"ok": True, "command": "history", "exit_code": cli.EXIT_OK, **payload}
        )
        return cli.EXIT_OK
    rows = payload.get("history") or []
    if not rows:
        cli.err_say("还没有派活记录。")
        return cli.EXIT_OK
    for row in rows:
        parts = [
            row.get("at") or "",
            row.get("target") or "",
            row.get("status") or "",
            str(row.get("duration_sec") or ""),
        ]
        cli.say("  ".join(filter(None, parts)))
    total = payload.get("total", len(rows))
    if total > len(rows):
        cli.err_say("还有 %d 条，用 -n 看更多。" % (total - len(rows)))
    return cli.EXIT_OK


def cmd_stats(args):
    if args.words:
        raise usage_error("stats", "stats 后面不用写别的。")
    service = Service()
    query = urlencode(_range_fields(args, "stats"))
    try:
        status, payload = service.ask("GET", "/stats" + ("?" + query if query else ""))
    except cli.CliError as exc:
        if exc.code == "refused" and exc.extra.get("http_status") == 404:
            raise outdated() from exc
        raise
    if status != 200:
        raise cli.CliError(
            "paihuo 没有返回统计数据。",
            [],
            str(payload.get("error") or ""),
            "refused",
            {"http_status": status},
        )
    if cli.JSON_MODE:
        cli.emit_json(
            {"ok": True, "command": "stats", "exit_code": cli.EXIT_OK, **payload}
        )
        return cli.EXIT_OK
    cli.say(
        "共 %s 次，成功率 %s，压缩比 %s"
        % (
            payload.get("count"),
            payload.get("success_rate"),
            payload.get("compression_ratio"),
        )
    )
    return cli.EXIT_OK


def read_args(command, argv):
    parser = argparse.ArgumentParser(prog="paihuo " + command, add_help=False, allow_abbrev=False)

    def refuse(message):
        raise usage_error(command, "命令行参数有误：%s" % message)

    parser.error = refuse
    parser.add_argument("words", nargs="*")
    for name in ("--json", "--verbose"):
        parser.add_argument(name, action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    if command == "history":
        parser.add_argument("-n", type=int, default=20)
    for name in ("since", "until", "target"):
        parser.add_argument("--" + name)
    try:
        argv = [os.fsencode(word).decode("utf-8") for word in argv]
    except UnicodeError:
        raise usage_error(command, "命令行里有不是 UTF-8 的文字。")
    return parser.parse_intermixed_args(argv)


def print_help():
    if cli.JSON_MODE:
        cli.emit_json({"ok": True, "command": "help", "usage": HELP_TEXT.rstrip()})
    else:
        cli.say(HELP_TEXT.rstrip())
    return cli.EXIT_OK


COMMANDS = {"history": cmd_history, "stats": cmd_stats}


def main(command, argv):
    from paihuo_tasks import open_streams

    open_streams()
    args = read_args(command, argv)
    cli.JSON_MODE = args.json or cli._env_truthy("PAIHUO_JSON")
    try:
        return print_help() if args.help else COMMANDS[command](args)
    except BrokenPipeError:
        return cli.EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2:]))