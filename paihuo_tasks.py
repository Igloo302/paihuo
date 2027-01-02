"""The commands that hand out work: targets, run, wait, show, send, sessions, cancel, events.

They are a client of the HTTP routes of the service that runs. paihuo_cli.py loads
this module only when one of them is called.
"""

from __future__ import annotations

import argparse
import calendar
import http.client
import json
import math
import os
import re
import secrets
import socket
import sys
import time
from urllib.parse import urlencode

import paihuo_cli as cli

EXIT_UNREACHABLE = 3
EXIT_NO_RESULT = 4  # Not yet: nothing has failed.
ANSWER_SEC = 100  # The service itself waits up to 90 s for another machine.
CHECK_SEC = 5
ASK_MAX_SEC = 60  # In one /wait. The service would allow 600.
LATE_SEC = 3  # For the whole conclusions, when the time of --timeout is up.
UNREAD_SEC = 60  # For a conclusion that the service cannot fetch.
FETCH_SEC = 10  # So long the service tries it each time.
BODY_MAX = 1_000_000  # As in paihuo.py.
TASKS_MAX = 32  # In one request, as there.
LINE_MAX = 300  # The service cuts a conclusion here when it is one of several.
SHOW_LINES = 500
CUT_LINES = (3000, 1500, 750)  # What the service leaves of a line that is too long.
MAY_BE_SENT = ("connection_lost", "no_answer")
OVER = ("waiting_for_input", "done", "failed", "missing")
RUN_LABEL = re.compile(r"run-[0-9a-f]{12}(?:-(\d+))?")  # And how many tasks it has, if `run` made it.
OWN_SID = re.compile(r"((?:[\w-]+/)?(?:acp|cli|a2a)-[0-9a-f]{8})-[0-9a-f-]+")
TARGET = re.compile(r"([\w-]+/)?[a-z][a-z0-9-]*:[A-Za-z0-9][A-Za-z0-9._-]*", re.A)
OWN_TARGET = re.compile(r"([\w-]+/)?(acp|cli|a2a):.*")
# Plugins that may be missing or switched off: the service says which, and how to get one.
WINDOW_KINDS = ("gemini", "grokbot", "doubao")
NO_ISLAND = "vibe-island/bin/island"  # In what the service says on a computer without it.
STOPPING = "paihuo is stopping"
ANSWER_IT = '看问题：paihuo show %s；回答：paihuo send %s "…"'
FAILED = re.compile(r"\s*FAIL([ :]|\s*$)")  # As is_fail_result() in paihuo.py.
USAGE = {
    "targets": "paihuo targets [--json]",
    "run": 'paihuo run <目标> [<目标> ...] "任务内容" [--folder 目录] [--model 名称]'
    " [--effort 名称] [--timeout 秒 | --no-wait] [--json]",
    "wait": "paihuo wait <sid> [<sid> ...] [--timeout 秒] [--json]",
    "show": "paihuo show <sid> [--json]",
    "send": 'paihuo send <sid> "接着说的话" [--timeout 秒 | --no-wait] [--json]',
    "sessions": "paihuo sessions [-n 20] [--json]",
    "cancel": "paihuo cancel <sid> [<sid> ...] [--json]",
    "events": "paihuo events [--once] [--json]",
}
DASH = '任务内容以 - 开头时，在它前面写 --：paihuo run cli:codex -- "-修复登录页"'
HELP_TEXT = """派活的命令（服务要先在运行：paihuo start）

用法：
  %s

选项：
  --folder 目录     在哪个目录里做。不写就是现在所在的目录；在用户目录或 / 里时，用 paihuo 的 workspace。
                    目标在别的机器上时，写那台机器上的路径；~ 要放在引号里
  --model 名称      指定模型，只对支持的目标有用
  --effort 名称     指定思考强度，只对支持的目标有用
  --timeout 秒      最多等几秒，取结论有时还要多等十几秒。不写就一直等。到时间任务不会停
  --no-wait         不等结果，只打印 sid；几个目标时打印 run-…，wait 和 cancel 都认它。
                    只有一个目标时，要等轮到它、有了 sid 才返回，最多 60 秒
  -n 数量           sessions 显示几个，默认 20
  --json            输出单行 JSON（events 为 JSONL，每行一个状态快照）
  --once            events 只收第一个 snapshot 帧后退出

任务内容写 - 就从标准输入读：paihuo run cli:codex - < task.md
%s
一次最多同时做 4 个，其余排队。排在别的命令后面时，最多等 60 秒，还轮不到就算失败。
run 会在任务末尾加一句话，请对方用一行 RESULT: 写出结论。标准输出上只有结论，其他的话在标准错误上。
sid 写前面一段就行，例如 cli-9e3b330c。

退出码：
  0    都做完了
  1    至少一个任务失败，或对方在等你回答；也可能是 paihuo 拒绝了
  2    命令写错了，什么都没有派出去
  3    服务没有运行，或连不上
  4    还没有结论：等的时间到了，任务还没做完；或者已经结束，但结论没取到。再等一次，不要重新派
  130  按了 Ctrl-C，任务会继续
""" % ("\n  ".join(USAGE.values()), DASH)
# (words in what the service says, what to do). The first that fits counts.
EXPLAINED = (
    (NO_ISLAND, "没有这个目标或会话：paihuo targets，paihuo sessions"),
    (r"unknown \S+ target", "没有这个目标，能派给谁：paihuo targets"),
    (
        r"folder is not allowed",
        "paihuo 不让用这个目录，由用户决定：放行它（见 README「允许的工作目录」），或者用 --folder 换一个",
    ),
    (r"folder must be", "目录不存在，或者不是绝对路径"),
    (r"concurrency limit", "同时做的活太多：等一个做完再派，或用 paihuo cancel 停下不再需要的会话"),
    (r"sid not found|run not found", "没有这个会话，看有哪些：paihuo sessions"),
    (r"ambiguous sid", "sid 写得太短，不止一个会话对得上"),
    (r"cannot send", "这个目标不能接着说，要重新派"),
    (r"turn in progress", "上一轮还没做完，先等：paihuo wait <sid>"),
    (r"^[a-z0-9-]+ session expired", "会话已经结束，不能接着说，要重新派"),
    (r"the command still runs", "paihuo 重启前启动的命令还在跑，它停不了，先看看那个程序"),
    (
        r"node unreachable|no answer from node",
        "那台机器没有回答，任务可能还在做：先看 paihuo wait <sid>，不要重新派",
    ),
)


def usage_error(command, message, *hints):
    return cli.CliError(message, ("用法：" + USAGE[command],) + hints, code="invalid_args")


def unreachable(code, message, hint="看是怎么回事：paihuo status", detail=""):
    return cli.CliError(message, [hint], detail, code, exit_code=EXIT_UNREACHABLE)


def outdated():
    message = "正在运行的 paihuo 是旧版本，还没有这个功能。"
    return unreachable("service_outdated", message, "重启它：paihuo restart（正在做的任务会停下）")


def explained(sid, error, stderr=""):
    """What the user can do about an error of the service, or "".

    Only `error` is in its words. In `stderr` an agent may use the same ones for
    something else, and there they are the reason that the user has to read.
    """
    error = NO_ISLAND if NO_ISLAND in str(stderr or "") else str(error or "")
    if not sid and error == "node unreachable":
        return "那台机器连不上，任务没有发出"  # With a sid it is there, and may go on.
    for pattern, advice in EXPLAINED:
        if re.search(pattern, error):
            look = "paihuo wait " + short(sid) if sid else "paihuo sessions"
            return advice.replace("paihuo wait <sid>", look)
    return ""


def advice_for(rows):
    """explained() for rows, each sentence once."""
    texts = [explained(row.get("sid"), row.get("error"), row.get("stderr")) for row in rows]
    return list(dict.fromkeys(filter(None, texts)))


def refused(status, payload, sid=""):
    detail = str(payload.get("stderr") or "").strip()
    error = one_line(payload.get("error"))
    message = "paihuo 没有照做：" + (error or one_line(detail) or "HTTP %d" % status)
    advice = explained(sid, error, detail)
    more = {"http_status": status}
    return cli.CliError(message, [advice] if advice else [], detail if error else "", "refused", more)


def encoded(body):
    return json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")


class Service(object):
    """The paihuo of this folder. It gets the key only after it has shown who it is."""

    def __init__(self):
        self.folder = cli.resolve_dir(None)
        try:
            self.port = cli.effective_port(self.folder)
        except cli.CliError as exc:  # Its hint names --port, which is not for these commands.
            hint = "把环境变量 PAIHUO_PORT 设成正确的端口，或者去掉它"
            raise cli.CliError(exc.message, [hint], exc.detail, exc.code)
        self.known = False
        try:
            self.key = cli.read_api_key(self.folder)
        except cli.CliError as exc:
            raise unreachable(exc.code, exc.message, exc.hints[0], exc.detail)
        if not cli.is_lock_held(self.folder):
            message = "paihuo 没有在运行（目录 %s）。" % self.folder
            raise unreachable("not_running", message, "启动它：paihuo start")
        self.known = self.is_paihuo()
        if not self.known:
            raise unreachable("port_in_use", "端口 %d 上是别的程序，不是 paihuo。" % self.port)

    def is_paihuo(self):
        """Asked without the key. /health would do too, but may take ten seconds."""
        try:
            status, server, _raw = self.exchange("GET", "/mcp", limit=CHECK_SEC)
        except cli.CliError as exc:
            if exc.code != "connection_lost":
                raise
            return False  # It speaks something else.
        return status == 401 and server.startswith("paihuo/")

    def exchange(self, method, path, body=None, key=None, limit=ANSWER_SEC):
        """One request. http.client goes to 127.0.0.1, whatever proxy is set."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=limit)
        try:
            headers = {"Authorization": b"Bearer " + key.encode("utf-8")} if key else {}
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.getheader("Server") or "", resp.read()
        except socket.timeout:
            message = "paihuo %d 秒没有回答。" % limit
            raise unreachable("no_answer", message, "看日志：paihuo logs")
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, ConnectionRefusedError) and not self.known:
                message = "paihuo 在运行，但端口 %d 连不上。" % self.port
                hint = "它可能正在启动或停止，过几秒再试；端口不对时，用环境变量 PAIHUO_PORT 指定"
                raise unreachable("not_running", message, hint)
            message = "和 paihuo 的连接断了，它可能停了或在重启。"
            raise unreachable("connection_lost", message, detail=repr(exc))
        except ValueError:  # A line break in the key. Its text holds the key: say nothing of it.
            raise self.wrong_key() from None
        finally:
            conn.close()

    def wrong_key(self):
        message = "密钥对不上：端口 %d 上的是另一个 paihuo，或者它启动之后 api-key.txt 换过。"
        return unreachable("auth_mismatch", message % self.port, "换过密钥就重启它：paihuo restart")

    def ask(self, method, path, body=None, limit=ANSWER_SEC):
        """Returns (status, the JSON object of the answer)."""
        raw = None if body is None else encoded(body)
        status, _server, raw = self.exchange(method, path, raw, self.key, limit)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            message = "看不懂 paihuo 的回答（HTTP %d）。" % status
            raise unreachable("invalid_answer", message, "看日志：paihuo logs")
        if status == 401:
            raise self.wrong_key()
        # With `node` another machine stops.
        if status == 503 and payload.get("error") == STOPPING and not payload.get("node"):
            message = "paihuo 正在停止。"
            raise unreachable("not_running", message, "过几秒再试，或者 paihuo start")
        if payload.get("error") in ("target required", "sid or run required"):
            raise outdated()  # We always name them, so it does not know `tasks` and `sids`.
        return status, payload

    def need(self, method, path, body=None, limit=ANSWER_SEC, sid=""):
        """The answer, if the service did what it was asked for."""
        status, payload = self.ask(method, path, body, limit)
        if status != 200 or payload.get("exit_code"):
            raise refused(status, payload, sid)
        return payload

    def iter_event_status(self, once=False):
        """Yield status snapshot objects from GET /events (SSE). Loopback only."""
        path = "/events?once=1" if once else "/events"
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        try:
            headers = {"Authorization": b"Bearer " + self.key.encode("utf-8")}
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            if resp.status == 401:
                raise self.wrong_key()
            if resp.status != 200:
                raw = resp.read()
                detail = ""
                message = "GET /events 返回 HTTP %d。" % resp.status
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and payload.get("error"):
                    message = "GET /events 失败：" + one_line(payload["error"])
                    detail = one_line(payload.get("detail") or "")
                raise unreachable("refused", message, detail=detail)
            kind = (resp.getheader("Content-Type") or "").lower()
            if "text/event-stream" not in kind:
                message = "GET /events 的 Content-Type 不是 text/event-stream。"
                raise unreachable("invalid_answer", message, "看日志：paihuo logs")
            got = False
            for payload in _iter_sse_status_payloads(resp):
                got = True
                yield payload
                if once:
                    return
            if not got:
                message = "GET /events 没有返回状态快照。"
                raise unreachable("invalid_answer", message, "看日志：paihuo logs")
            message = "和 paihuo 的连接断了，它可能停了或在重启。"
            raise unreachable("connection_lost", message, detail="GET /events stream ended")
        except ValueError:  # A line break in the key. Its text holds the key: say nothing of it.
            raise self.wrong_key() from None
        except (BrokenPipeError, ConnectionResetError, OSError, http.client.HTTPException) as exc:
            message = "和 paihuo 的连接断了，它可能停了或在重启。"
            raise unreachable("connection_lost", message, detail=repr(exc)) from None
        finally:
            conn.close()


def _parse_sse_lines(lines):
    """One SSE event block (line bytes without trailing newline). Returns (event name, data)."""
    event_name = None
    data_lines = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r")
        if not line or line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    if not data_lines:
        return event_name, None
    return event_name, json.loads("\n".join(data_lines))


def _iter_sse_status_payloads(readable):
    """Yield JSON status objects from SSE frames as each frame arrives on the wire."""
    pending = []
    while True:
        raw = readable.readline()
        if raw == b"":
            if pending:
                _name, payload = _parse_sse_lines(pending)
                if isinstance(payload, dict):
                    yield payload
            return
        stripped = raw.rstrip(b"\r\n")
        if stripped == b"":
            if pending:
                _name, payload = _parse_sse_lines(pending)
                pending = []
                if isinstance(payload, dict):
                    yield payload
            continue
        if stripped.startswith(b":"):
            continue
        pending.append(stripped)


def _format_status_event(payload):
    return (
        "status seq=%s paused=%s running=%s attention=%s failed=%s reason=%s"
        % (
            payload.get("seq"),
            "true" if payload.get("paused") else "false",
            payload.get("running"),
            payload.get("attention"),
            payload.get("failed"),
            payload.get("reason") or "",
        )
    )


def one_line(text):
    return " ".join(str(text or "").split())


def short(sid):
    """A sid as a person reads it. The service finds the session by the beginning."""
    match = OWN_SID.fullmatch(sid or "")
    return match.group(1) if match else sid or ""


def name_of(row):
    return row.get("target") or short(row.get("sid"))


def over(row):
    """Not by `status` alone: it is "failed" too while a machine cannot be reached,
    and the service writes it a moment after `activity`."""
    return row.get("activity") in OVER and row.get("status") not in ("queued", "running")


def unread(row):
    """The turn is over, but the service could not fetch the conclusion.

    Its `status` is "failed" then, but nobody knows how the task went.
    """
    return over(row) and bool(row.get("error")) and not row.get("result")


def overtaken(row):
    """Another message came before the conclusion: only that of the latest turn is left.

    For the row of a batch, which is about its task, it never comes any more.
    """
    return unread(row) and "that of the latest turn" in one_line(row["error"])


def failed(row):
    return over(row) and row.get("status") != "ok" and not unread(row)


def asks(row):
    """It has ended with a question and no conclusion: nothing is done yet."""
    return over(row) and not failed(row) and bool(row.get("attention")) and not row.get("result")


def trouble(row):
    """What the user should know of a task that goes on, or ""."""
    if over(row):
        return ""
    if row.get("error"):
        return one_line(row["error"]) + "，还在试"
    if row.get("attention"):
        return "在 Vibe Island 里等你处理（%s）" % one_line(row["attention"])
    return ""


def why_unread(row):
    """What a line says about a conclusion that is missing."""
    # The service gives the reason in brackets, behind words for those who use HTTP.
    reason = re.search(r"could not be fetched[^(]*\((.*)\)$", one_line(row["error"]))
    parts = [reason.group(1) if reason else row["error"], one_line(row.get("stderr"))[:200]]
    return "已经结束，但结论没取到（%s）" % "：".join(filter(None, parts))


def word(row):
    if unread(row):
        return "没取到"
    if asks(row):
        return "等你"
    if over(row):
        return {"ok": "完成", "timed_out": "超时"}.get(row.get("status"), "失败")
    return "排队" if row.get("status") == "queued" else "在做"


def conclusion(row):
    """The result, or a line for a task that the service gave up: `error` is the whole of it."""
    if failed(row) and (row.get("error") or not row.get("result")):
        return ("FAIL " + one_line(row.get("error"))).rstrip()
    return row.get("result") or ""


def in_a_line(row):
    """The conclusion as one line, and if that is not all of it, how to see the rest."""
    text, sid = one_line(conclusion(row)), short(row.get("sid"))
    if len(text) < LINE_MAX:
        return text
    return text[:LINE_MAX] + "…" + ("（完整结论：paihuo wait %s）" % sid if sid else "")


def note(row):
    """What a line says about a task after its name."""
    sid = short(row.get("sid"))
    if unread(row):
        return why_unread(row)
    if asks(row):
        return "它在问你。" + ANSWER_IT % (sid, sid)
    if over(row):
        return in_a_line(row) or "没有结论行，看全文：paihuo show " + sid
    if row.get("status") == "queued":
        return "还没开始"
    return trouble(row) or "已经 %d 秒" % (row.get("duration_sec") or 0)


def line_of(row):
    sid = short(row.get("sid")) if row.get("target") else ""
    return "  ".join(filter(None, ["[%s] %s" % (word(row), name_of(row)), sid, note(row)]))


class Watch(object):
    """Waits for the tasks of one command, and says on stderr what changes."""

    def __init__(self, command, service, query, limit=None, options=None, **about):
        self.command, self.service, self.query = command, service, query
        self.limit = limit
        self.end = None if limit is None else time.monotonic() + limit
        self.options = options  # Those that the user gave to `run`, None elsewhere.
        self.about = about  # Fields for --json.
        self.sending = True  # Until the service has shown that it has these tasks.
        self.rows = []

    def handle(self):
        """What `wait` and `cancel` need to find these tasks again."""
        sids = [row.get("sid") for row in self.rows]
        if "run" in self.query and (len(sids) != 1 or not sids[0]):
            return self.query["run"]
        sids = sids or self.query["sids"].split(",")
        return " ".join(sids if cli.JSON_MODE else map(short, sids))

    def wait_again(self):
        """With the same limit: whoever has set it may have to end in time."""
        limit = "" if self.limit is None else " --timeout %d" % self.limit
        return "paihuo wait " + self.handle() + limit

    def is_over(self):
        return bool(self.rows) and all(map(over, self.rows))

    def state(self):
        left = [row for row in self.rows if not over(row)]
        waiting = left and all(row.get("status") == "queued" for row in left)
        return "任务还没开始。" if waiting else "任务还在做。"

    def forgotten(self):
        """How many tasks of the label are in no row. After a restart the service
        knows only those that have begun."""
        label = RUN_LABEL.fullmatch(self.query.get("run") or "")
        return max(0, int(label.group(1) or 0) - len(self.rows)) if label else 0

    def take(self, rows):
        """The newest rows; says what is new in them."""
        # A session that another machine does not know comes without a reason.
        unknown = {"error": "sid not found", "result": "FAIL sid not found"}
        rows = [
            dict(row, **unknown) if row.get("activity") == "missing" and not row.get("error") else row
            for row in rows
        ]
        known, self.rows, self.sending = self.rows, rows, False
        for number, row in enumerate(rows):
            self.tell(row, known[number] if number < len(known) else None)

    def tell(self, row, before):
        name = name_of(row)
        if row.get("sid") and not (before or {}).get("sid"):
            if self.options is not None:
                cli.err_say("[派出] %s  %s" % (name, short(row["sid"])))
            unused = [key for key in row.get("ignored") or () if self.gave(key)]
            if unused:
                cli.err_say("[注意] %s 用不上：%s" % (name, "、".join("--" + key for key in unused)))
        if over(row):
            # Not for what was over at the first look, and not at the end.
            if before and not over(before) and not self.is_over():
                cli.err_say("[%s] %s" % (word(row), name))
        elif trouble(row) and trouble(row) != trouble(before or {}):
            cli.err_say("[注意] %s：%s" % (name, trouble(row)))
        elif not before and row.get("status") == "queued":
            cli.err_say("[排队] " + name)

    def gave(self, option):
        """Whether the user gave it to `run`, which always sends a folder of its own."""
        return option != "folder" if self.options is None else option in self.options

    def ask(self, seconds):
        query = dict(self.query, summary="true", timeout=seconds)
        limit = seconds + ANSWER_SEC
        answer = self.service.need("GET", "/wait?" + urlencode(query), limit=limit)
        if "counts" not in answer:
            raise outdated()
        self.take(answer["sessions"])

    def until_over(self):
        """True when all tasks are over, False when the time is up.

        It asks for longer and longer: quick tasks come back quickly, and long ones
        do not fill the log of the service.
        """
        step, news = 1, time.monotonic()
        while not self.is_over():
            seconds, count = step, sum(map(over, self.rows))
            if self.end is not None:
                left = self.end - time.monotonic()
                if left <= 0:
                    return False
                seconds = min(step, math.ceil(left))
            self.ask(seconds)
            now = time.monotonic()
            if sum(map(over, self.rows)) > count:
                news = now
            elif now - news >= ASK_MAX_SEC:
                news = now
                self.say_that_it_goes_on()
            step = min(2 * step, ASK_MAX_SEC)
        return True

    def until_read(self):
        """When all is over: ask again for conclusions that the service could not fetch.

        Vibe Island or the other machine may be back soon. But it may also have lost the
        session, so not for ever. True if all tasks are still over.
        """
        pause, end = 1, time.monotonic() + UNREAD_SEC  # The service may refuse at once.
        if self.end is not None:
            end = min(end, self.end)

        def missing():
            left = filter(unread, self.rows) if time.monotonic() < end else ()
            return [row for row in left if not ("run" in self.query and overtaken(row))]

        for row in missing():
            cli.err_say("[注意] %s：%s，还在试" % (name_of(row), why_unread(row)))
        while missing():
            time.sleep(min(pause, max(0, end - time.monotonic())))
            pause = min(2 * pause, FETCH_SEC)
            self.ask(max(1, min(FETCH_SEC, math.ceil(end - time.monotonic()))))
        return self.until_over()  # Somebody may have sent the next message.

    def say_that_it_goes_on(self):
        rows = [row for row in self.rows if not over(row)]
        times = ["（%d 秒）" % row["duration_sec"] if row.get("duration_sec") else "" for row in rows]
        times = ["（还没开始）" if row.get("status") == "queued" else sec for row, sec in zip(rows, times)]
        cli.err_say("还在做：" + "、".join(name_of(row) + sec for row, sec in zip(rows, times)))

    def emit(self, exit_code, code="", message="", hints=()):
        out = dict({"ok": not exit_code, "command": self.command, "exit_code": exit_code}, **self.about)
        if exit_code:
            out.update(code=code, message=message, hints=list(hints))
        cli.emit_json(dict(out, sessions=self.rows))

    def go(self, work):
        """work(), and if it is cut off, how to come back to the tasks."""
        try:
            return work()
        except KeyboardInterrupt:
            return self.given_up()
        except cli.CliError as exc:
            raise self.lost(exc)
        except BrokenPipeError:
            raise  # main() knows what to do.
        except Exception as exc:  # Whatever it is, the tasks go on.
            message = "发生未预期错误：%s" % exc
            raise self.lost(cli.CliError(message, detail=repr(exc), code="unexpected_error"))

    def given_up(self):
        """After Ctrl-C: the tasks go on without us."""
        again, message = self.wait_again(), "不等了，" + self.state()
        ways = ["接着等：" + again, "停下：  paihuo cancel " + self.handle()]
        if self.is_over():
            message, ways = "任务已经做完，结论还没显示。", ["看结论：" + again]
        elif self.sending and self.command == "send":
            message, ways = "不等了，消息可能已经发出。", ["先看：" + again]
        if cli.JSON_MODE:
            self.emit(cli.EXIT_CANCELLED, "cancelled", message, ways[:1])
        else:
            cli.err_say("\n" + "\n".join([message] + ways))
        return cli.EXIT_CANCELLED

    def lost(self, exc):
        """The error, and if the service has the tasks or may have them, the way back."""
        if self.sending and exc.code not in MAY_BE_SENT:
            return exc
        message, look = exc.message, self.wait_again()
        if self.sending and self.command == "send":
            hints = ["消息可能已经发出，先看：" + look]
        elif exc.code == "service_outdated":  # Only `send` gets here: /send is no new route.
            message = "消息已经发出，但正在运行的 paihuo 是旧版本，不能在这里等结论。"
            hints = ["看它做得怎样：paihuo show " + self.handle(), "做完之后重启它：paihuo restart"]
        elif exc.code == "connection_lost":
            hints = ["它回来之后：" + look]
        else:
            hints = exc.hints + ["接着等：" + look]
        extra = dict(exc.extra, sessions=self.rows, **self.about)
        return cli.CliError(message, hints, exc.detail, exc.code, extra, exc.exit_code)


def last_result(service, sid, limit):
    """The answer of /show for the latest turn of a session, None if it does not come."""
    if limit <= 0:
        return None
    query = urlencode({"sid": sid, "extract": "result"})
    try:
        status, answer = service.ask("GET", "/show?" + query, limit=limit)
    except cli.CliError:
        return None  # The row is good enough.
    # With an `exit_code`, Vibe Island has failed.
    return None if status != 200 or answer.get("exit_code") else answer


def with_whole_result(service, row, limit):
    """The row has one line of the conclusion, and LINE_MAX characters of it at most."""
    if not over(row) or not row.get("sid") or row.get("error"):
        return row
    line = row.get("result") or ""
    answer = last_result(service, row["sid"], limit)
    if answer and one_line(answer.get("result"))[:LINE_MAX] == line:
        files = {"files": answer["files"]} if answer.get("files") else {}
        return dict(row, result=answer.get("result") or "", **files)
    if len(line) < LINE_MAX:
        return row
    # An answer that does not fit is that of a later turn. Then the rest is gone.
    way = "。" if answer else "；完整的：paihuo wait " + short(row["sid"])
    cli.err_say("[注意] 结论太长，只有开头" + way)
    return dict(row, truncated=True)


def whole_rows(watch):
    """The rows with the whole conclusions, as far as these come in time."""
    now = time.monotonic()
    end = now + ANSWER_SEC if watch.end is None else max(now, watch.end) + LATE_SEC
    rows = list(watch.rows)
    # Those of other machines last: a slow one must not cost the rest their turn.
    for n in sorted(range(len(rows)), key=lambda n: "/" in (rows[n].get("sid") or "")):
        rows[n] = with_whole_result(watch.service, rows[n], end - time.monotonic())
    return rows


def reason_of(row):
    """Why a task has failed, if its line alone does not say it."""
    # Not from the result: there an agent may use the same words for something else.
    advice = explained(row.get("sid"), row.get("error"), row.get("stderr"))
    reason = advice or "\n".join(str(row.get("stderr") or "").strip().splitlines()[-3:])
    if reason or row.get("error") or not row.get("result") or FAILED.match(row["result"]):
        return reason
    return "没有做完，上面是它最后的结论"


def print_rows(rows, several):
    if several:
        # In one piece, for a reader that takes only the first line.
        cli.say("\n".join(map(line_of, rows)))
        return
    for row in filter(over, rows):
        if conclusion(row):
            cli.say(conclusion(row).rstrip("\n"))
        else:
            cli.err_say("[%s] %s" % (word(row), note(row)))
        say_files(row.get("files"))


def say_files(paths):
    for path in paths or ():
        cli.err_say("[文件] " + path)


def finish(watch):
    """Wait, and print the conclusions; returns the exit code."""
    done = watch.until_over() and watch.until_read()
    if cli.JSON_MODE or len(watch.rows) == 1:  # A line among others is short anyway.
        watch.rows = whole_rows(watch)
    return print_end(watch, done)


def print_end(watch, done):
    bad = [row for row in watch.rows if failed(row)]
    asking = [row for row in watch.rows if asks(row)]
    gone = watch.forgotten()
    lost = ["有 %d 个任务没有开始过（paihuo 重启过，或者当时没派成），要重新派" % gone] if gone else []
    way = "接着等：" + watch.wait_again()
    late = list(filter(unread, watch.rows))
    if done and late and all(map(overtaken, late)):  # The label would say the same again.
        sids = [row["sid"] if cli.JSON_MODE else short(row["sid"]) for row in late]
        way = "最近一轮的结论：paihuo wait " + " ".join(sids)
    if not done:  # First: whoever reads "failed" would not wait any longer.
        end = EXIT_NO_RESULT, "still_running", "时间到了，" + watch.state(), [way]
    elif any(map(unread, watch.rows)):
        end = EXIT_NO_RESULT, "no_conclusion", "任务已经结束，但结论没取到，不要重新派。", [way]
    elif bad or gone:
        end = cli.EXIT_ERROR, "task_failed", "有任务没有做成。", advice_for(bad) + lost
    elif asking:
        hints = [ANSWER_IT % (row.get("sid"), row.get("sid")) for row in asking]
        end = cli.EXIT_ERROR, "needs_input", "对方在等你回答。", hints
    else:
        end = (cli.EXIT_OK,)
    if cli.JSON_MODE:
        watch.emit(*end)
        return end[0]
    print_rows(watch.rows, len(watch.rows) + gone > 1)
    for why in ["%s：%s" % (name_of(row), reason_of(row)) for row in bad if reason_of(row)] + lost:
        cli.err_say("[失败] " + why)
    if end[0] == EXIT_NO_RESULT:
        cli.err_say(("不要重新派。" if done else end[2]) + way)
    return end[0]


def text_of(command, word):
    """The text of a task: the word itself, or standard input for "-"."""
    if word == "-":
        if sys.stdin and sys.stdin.isatty():
            cli.err_say("输入任务内容，最后按 Ctrl-D：")
        try:
            word = sys.stdin.buffer.read().decode("utf-8-sig") if sys.stdin else ""
        except UnicodeDecodeError:
            raise usage_error(command, "标准输入不是 UTF-8 文本。")
    if not word.strip():
        raise usage_error(command, "任务内容是空的。")
    return word


def check_size(command, body):
    size = len(encoded(body))
    if size > BODY_MAX:  # The service would only say "invalid json".
        message = "任务内容太长（%d 字节，最多约 %d）：把材料放进文件，在任务里写它的路径。"
        raise usage_error(command, message % (size, BODY_MAX))


def time_limit(command, args):
    """The seconds of --timeout, None without it."""
    raw = args.timeout
    if raw is None:
        return None
    if getattr(args, "no_wait", False):
        raise usage_error(command, "--no-wait 和 --timeout 不能一起用。")
    if not raw.isascii() or not raw.isdigit() or len(raw) > 9 or int(raw) < 1:
        raise usage_error(command, "--timeout 要写秒数，从 1 起，不是 %r。" % raw)
    return int(raw)


def check_count(command, words):
    if len(words) > TASKS_MAX:
        raise usage_error(command, "一次最多 %d 个，这里有 %d 个。" % (TASKS_MAX, len(words)))


def is_remote(target):
    return "/" in target.partition(":")[0]


def folder_for(target, named):
    """The folder that goes out with a task; None leaves it to paihuo."""
    if named is not None and is_remote(target):
        return named  # A path of that machine.
    try:
        if named is not None:
            return os.path.abspath(os.path.expanduser(named))
        if is_remote(target) or target.startswith("a2a:"):
            return None  # Our folder means nothing there.
        here = os.getcwd()
    except OSError:
        raise usage_error("run", "现在所在的目录已经不在了，换个目录再派。")
    # A new terminal and cron begin in one of these: that says nothing about the task.
    nowhere = ("/", os.path.realpath(os.path.expanduser("~")))
    return None if os.path.realpath(here) in nowhere else here


def say_folders(tasks, rows):
    """Where the tasks run: one line for each case."""
    lines = []
    for task, row in zip(tasks, rows):
        target = task["target"]
        kind = target.partition("/")[2] if is_remote(target) else target
        if kind.startswith("a2a:") or "folder" in (row.get("ignored") or ()):
            continue
        if "folder" in task:
            lines.append(task["folder"])
        elif is_remote(target):
            lines.append(target + " 在那台机器的 workspace 里做，要指定就加 --folder")
        else:
            lines.append("没有指定，在 paihuo 的 workspace 里做")
    for line in dict.fromkeys(lines):
        cli.err_say("目录：" + line)


def check_targets(service, targets):
    """A word of a text without quotes must not start anything.

    Only a strange name is looked up: the list may take a minute. `fix:typo` is one
    only next to another target, that would begin to work on the rest of the text.
    """
    shape = OWN_TARGET if len(targets) > 1 else TARGET
    strange = [target for target in targets if not shape.fullmatch(target)]
    if not strange:
        return
    rows, answer = listed(service, "targets")
    known = [row.get("id") for row in rows]
    # The targets of these may be missing in the list. The service can say why.
    groups = set(WINDOW_KINDS).union(answer.get("nodes") or (), answer.get("plugins") or ())
    for target in strange:
        in_group = TARGET.fullmatch(target) and re.split("[/:]", target)[0] in groups
        if target not in known and not in_group:
            message = "没有目标 %s。任务内容要放在引号里；能派给谁：paihuo targets" % target
            hints = [answer["hint"]] if answer.get("hint") else []
            raise usage_error("run", message, *hints)


def cmd_run(args):
    if len(args.words) < 2:
        message = "要写目标和任务内容，任务内容放在引号里；从标准输入读就写 - 。"
        raise usage_error("run", message)
    targets, last = args.words[:-1], args.words[-1]
    if TARGET.fullmatch(last):
        message = "最后一个参数是任务内容，%s 像是目标。真要把它当任务内容，从标准输入传。"
        raise usage_error("run", message % last)
    check_count("run", targets)
    if args.folder is not None and not args.folder.strip():
        raise usage_error("run", "--folder 后面是空的。")
    limit = time_limit("run", args)
    text = text_of("run", last)
    tasks = [{"target": target, "folder": folder_for(target, args.folder)} for target in targets]
    tasks = [{key: value for key, value in task.items() if value} for task in tasks]
    # A label of our own: it is known also if the first answer never comes. By the
    # number `wait` sees that a task is missing.
    label = "run-%s-%d" % (secrets.token_hex(6), len(tasks))
    body = {"run": label, "tasks": tasks, "text": text, "report": True}
    body.update({key: getattr(args, key) for key in ("model", "effort") if getattr(args, key)})
    several = args.no_wait and len(tasks) > 1
    if not several:  # So the first answer has the sid, and quick tasks are over.
        body.update(wait=True, timeout=1)
    check_size("run", body)
    service = Service()
    check_targets(service, targets)
    options = [key for key in ("folder", "model", "effort") if getattr(args, key)]
    folder = next((task["folder"] for task in tasks if "folder" in task), None)
    watch = Watch("run", service, {"run": label}, limit, options, run=label, folder=folder)

    def work():
        answer = service.need("POST", "/start", body)
        watch.sending = False
        rows = answer["tasks" if several else "sessions"]
        say_folders(tasks, rows)
        if several:
            watch.rows = rows
            return handed_over(watch, label)
        watch.take(rows)
        if args.no_wait:
            return run_without_waiting(watch)
        if not watch.is_over() and sys.stderr.isatty():
            cli.err_say("等它做完。按 Ctrl-C 只是不等了，任务会继续。")
        return finish(watch)

    return watch.go(work)


def run_without_waiting(watch):
    """One task with --no-wait: it may wait in line first, and has no sid until then."""
    seconds = 1
    while not watch.rows[0].get("sid") and not watch.is_over():
        watch.ask(seconds)
        seconds = min(5, seconds + 1)
    if not watch.rows[0].get("sid"):
        return print_end(watch, True)
    return handed_over(watch, watch.rows[0]["sid"])


def handed_over(watch, handle):
    """After --no-wait: how to come back to the tasks."""
    if cli.JSON_MODE:
        keys = ("target", "sid", "status", "ignored")
        watch.rows = [{key: row.get(key) for key in keys if key in row} for row in watch.rows]
        watch.emit(cli.EXIT_OK)
        return cli.EXIT_OK
    count = "派出了 %d 个。" % len(watch.rows) if len(watch.rows) > 1 else ""
    cli.say(handle)
    cli.err_say("%s等结果：paihuo wait %s" % (count, short(handle)))
    return cli.EXIT_OK


def selector(command, words):
    """The query for sids, or for the label of a `run`."""
    if not words or not all(word.strip() for word in words):
        raise usage_error(command, "要写 sid。看有哪些：paihuo sessions")
    labels = [word for word in words if RUN_LABEL.fullmatch(word)]
    if labels and len(words) > 1:
        raise usage_error(command, "run-… 只能单独写，不能和 sid 一起。")
    return {"run": labels[0]} if labels else {"sids": ",".join(words)}


def cmd_wait(args):
    query = selector("wait", args.words)
    check_count("wait", args.words)
    about = {"run": query["run"]} if "run" in query else {}
    limit = time_limit("wait", args)
    watch = Watch("wait", Service(), query, limit, **about)
    return watch.go(lambda: finish(watch))


def cmd_send(args):
    if len(args.words) != 2 or not args.words[0].strip():
        raise usage_error("send", "要写一个 sid 和要说的话，话放在引号里。")
    limit = time_limit("send", args)
    sid, last = args.words
    body = {"sid": sid, "text": text_of("send", last)}
    check_size("send", body)
    service = Service()
    watch = Watch("send", service, {"sids": sid}, limit)

    def work():
        seconds = min(ANSWER_SEC, limit or ANSWER_SEC)
        try:
            answer = service.need("POST", "/send", body, seconds, sid)
        except cli.CliError as exc:
            if exc.code == "no_answer" and seconds == limit:
                return perhaps_sent(watch)
            raise
        real = answer.get("sid") or sid  # Vibe Island names none.
        watch.sending, watch.query, watch.rows = False, {"sids": real}, [{"sid": real}]
        if args.no_wait:
            return handed_over(watch, real)
        return finish(watch)

    return watch.go(work)


def perhaps_sent(watch):
    """The time is up, and an agent that has to start first has not taken the message yet."""
    message, way = "时间到了，消息可能已经发出，不要再发一次。", "先看：" + watch.wait_again()
    if cli.JSON_MODE:
        watch.emit(EXIT_NO_RESULT, "still_running", message, [way])
    else:
        cli.err_say(message + way)
    return EXIT_NO_RESULT


def page_of(service, sid, offset):
    """(answer, what it shows) for one part of a text, the newest first."""
    query = urlencode({"sid": sid, "limit": SHOW_LINES, "offset": offset})
    answer = service.need("GET", "/show?" + query, sid=sid)
    try:
        page = json.loads(answer.get("stdout") or "{}")
    except ValueError:
        page = None
    return answer, page if isinstance(page, dict) else {"markdown": answer["stdout"]}


def lines_of(page):
    return [item.get("text") or item.get("summary") or "" for item in page.get("items") or ()]


def has_more(page):
    lines = lines_of(page)
    return bool(lines) and (bool(page.get("truncated")) or len(lines) == SHOW_LINES)


def older_lines(service, sid, page):
    """(the lines before those of a page, whether one of all is cut off)."""
    pages, count = [page], len(lines_of(page))
    while has_more(pages[-1]):
        pages.append(page_of(service, sid, count)[1])
        count += len(lines_of(pages[-1]))
    lines = [lines_of(page) for page in pages]
    cut = any(
        page.get("truncated") and len(part) == 1 and len(part[0]) in CUT_LINES
        for page, part in zip(pages, lines)
    )
    return [line for part in reversed(lines[1:]) for line in part], cut


def whole_text(service, sid, page):
    """(the text of the latest turn, what to say if it is not all of it)."""
    newest = "\n".join(lines_of(page))
    if not newest and page.get("markdown"):
        cut = page.get("markdown_truncated")
        return page["markdown"].rstrip("\n"), "内容太长，只显示最近的部分。" if cut else ""
    if not has_more(page):
        return newest, ""
    state = service.ask("GET", "/wait?" + urlencode({"sid": sid, "timeout": 1}))[1]
    if state.get("activity") not in OVER:  # The log grows, and lines would come twice.
        return newest, "还在做，只显示最近的部分。"
    older, cut = older_lines(service, sid, page)
    log = os.path.join(service.folder, "logs", sid + ".md")
    where = "：完整日志在 " + log if os.path.isfile(log) else "。"
    return "\n".join(older + [newest]), "[注意] 有的行太长，只有开头" + where if cut else ""


def cmd_show(args):
    if len(args.words) != 1 or not args.words[0].strip():
        raise usage_error("show", "要写一个 sid。看有哪些：paihuo sessions")
    service = Service()
    answer, page = page_of(service, args.words[0], 0)
    sid, files = page.get("sid") or args.words[0], page.get("files") or []
    text, missing = whole_text(service, sid, page)
    if cli.JSON_MODE:
        keys = ("duration_sec", "process_exit_code", "attention")
        out = {"ok": True, "command": "show", "sid": sid, "text": text, "files": files}
        out.update({key: answer[key] for key in keys if key in answer})
        cli.emit_json(dict(out, truncated=True) if missing else out)
        return cli.EXIT_OK
    if text:
        cli.say(text)
    # It may come yet, or never: after a failure the reason is there.
    nothing = "没有内容。看结论：paihuo wait " + short(sid)
    for words in filter(None, [missing, "" if text else nothing]):
        cli.err_say(words)
    say_files(files)
    return cli.EXIT_OK


def listed(service, kind):
    """(rows, answer) of /targets or /sessions."""
    status, answer = service.ask("GET", "/" + kind)
    # `exit_code` is that of Vibe Island; the rows of paihuo are there all the same.
    if status != 200:
        raise refused(status, answer)
    return json.loads(answer["stdout"])[kind], answer


def say_problems(answer):
    """Who is missing in a list, and why."""
    for group in ("nodes", "plugins"):
        for name, state in (answer.get(group) or {}).items():
            if state != "ok":
                cli.err_say("[注意] %s：%s" % (name, one_line(state)))
    if answer.get("island") in ("not_running", "error"):
        cli.err_say("[注意] " + (answer.get("hint") or "Vibe Island 响应异常，不影响其他目标。"))


def cmd_targets(args):
    if args.words:
        raise usage_error("targets", "targets 后面不用写别的。")
    rows, answer = listed(Service(), "targets")
    if cli.JSON_MODE:
        more = {key: answer[key] for key in ("nodes", "plugins", "island") if key in answer}
        cli.emit_json(dict({"ok": True, "command": "targets", "targets": rows}, **more))
        return cli.EXIT_OK
    if rows:
        cli.say("\n".join(str(row.get("id")) for row in rows))
    else:
        cli.err_say("一个目标都没有，看缺什么：paihuo scan")
    say_problems(answer)
    return cli.EXIT_OK


def began_at(row):
    """When a session began, by the clock of this computer, or ""."""
    try:
        began = time.strptime(row.get("createdAt"), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return ""  # Vibe Island has times of its own.
    return time.strftime("%m-%d %H:%M", time.localtime(calendar.timegm(began)))


def created_at(row):
    """The same in seconds, for sorting; 0 if it cannot be read."""
    value = row.get("createdAt")
    if isinstance(value, (int, float)):  # Vibe Island may count in milliseconds.
        return value / 1000 if value >= 1e11 else value
    try:
        return calendar.timegm(time.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def session_line(row):
    if row.get("attention"):
        state = "等你"
    elif not over(row):
        state = "在做"
    else:
        lost = row["activity"] == "failed" or FAILED.match(row.get("result") or "")
        state = "失败" if lost else "完成"
    text = row.get("result") or (row.get("preview") or {}).get("user")
    parts = [began_at(row), short(row.get("sid")), row.get("target") or row.get("agent")]
    head = "  ".join(filter(None, parts + [one_line(text)[:80]]))
    return "[%s] %s" % (state, head)


def cmd_sessions(args):
    if args.words:
        raise usage_error("sessions", "sessions 后面不用写别的。")
    if args.n < 1:
        raise usage_error("sessions", "-n 要从 1 起。")
    rows, answer = listed(Service(), "sessions")
    # The service puts those of other machines behind all of its own.
    rows = sorted(rows, key=created_at, reverse=True)
    shown, total = rows[: args.n], len(rows)
    if cli.JSON_MODE:
        more = {key: answer[key] for key in ("nodes", "island") if key in answer}
        out = {"ok": True, "command": "sessions", "total": total, "sessions": shown}
        cli.emit_json(dict(out, **more))
        return cli.EXIT_OK
    if shown:
        cli.say("\n".join(map(session_line, shown)))
    else:
        cli.err_say("还没有会话。")
    if total > len(shown):
        cli.err_say("还有 %d 个，用 -n 看更多。" % (total - len(shown)))
    say_problems(answer)
    return cli.EXIT_OK


def stop(service, sid):
    """Stop one task and say so; returns its row."""
    status, answer = service.ask("POST", "/stop", {"sid": sid})
    if status == 200 and not answer.get("exit_code"):
        stays = "  对话还在，可以用 send 接着说" if answer.get("note") else ""
        cli.say("[停下] %s%s" % (short(sid), stays))
        return dict({"sid": sid, "stopped": True}, **({"note": answer["note"]} if stays else {}))
    error = one_line(answer.get("error") or answer.get("stderr") or "HTTP %d" % status)
    advice = explained(sid, answer.get("error"), answer.get("stderr"))
    cli.err_say("[失败] %s：%s" % (short(sid), advice or error))
    return {"sid": sid, "stopped": False, "error": error}


def stop_run(service, run):
    """Stop the tasks of a label. One in line begins when the one before it ends."""
    stopped = {}
    waiting, told = True, False
    while waiting:
        query = urlencode({"run": run, "summary": "true", "timeout": 1})
        rows = service.need("GET", "/wait?" + query, limit=ANSWER_SEC)["sessions"]
        for row in rows:
            sid = row.get("sid")
            if sid and sid not in stopped and not over(row):
                stopped[sid] = stop(service, sid)
        waiting = any(not over(row) and not row.get("sid") for row in rows)
        if waiting and not told:
            cli.err_say("还有任务在排队，轮到它才能停；60 秒还轮不到，它自己会放弃。")
            told = True
    return list(stopped.values())


def cmd_cancel(args):
    query = selector("cancel", args.words)
    service = Service()
    if "run" in query:
        rows = stop_run(service, query["run"])
    else:
        rows = [stop(service, sid) for sid in dict.fromkeys(args.words)]
    code = cli.EXIT_OK if all(row["stopped"] for row in rows) else cli.EXIT_ERROR
    if cli.JSON_MODE:
        out = {"ok": code == cli.EXIT_OK, "command": "cancel", "exit_code": code}
        if code:
            out.update(code="not_stopped", message="有任务没有停下。", hints=advice_for(rows))
        cli.emit_json(dict(out, sessions=rows))
    elif not rows:
        cli.err_say("没有还在做的任务。")
    return code


def cmd_events(args):
    if args.words:
        raise usage_error("events", "events 后面不用写别的。")
    service = Service()
    try:
        for payload in service.iter_event_status(once=args.once):
            if cli.JSON_MODE:
                sys.stdout.write(
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                sys.stdout.flush()
            else:
                cli.say(_format_status_event(payload))
    except KeyboardInterrupt:
        return cli.EXIT_CANCELLED
    return cli.EXIT_OK


def print_help():
    if cli.JSON_MODE:
        cli.emit_json({"ok": True, "command": "help", "usage": HELP_TEXT.rstrip()})
    else:
        cli.say(HELP_TEXT.rstrip())
    return cli.EXIT_OK


COMMANDS = {
    "targets": cmd_targets,
    "run": cmd_run,
    "wait": cmd_wait,
    "show": cmd_show,
    "send": cmd_send,
    "sessions": cmd_sessions,
    "cancel": cmd_cancel,
    "events": cmd_events,
}


def read_args(command, argv):
    parser = argparse.ArgumentParser(prog="paihuo " + command, add_help=False, allow_abbrev=False)

    def refuse(message):
        hints = [DASH] if command in ("run", "send") else []
        raise usage_error(command, "命令行参数有误：%s" % message, *hints)

    parser.error = refuse
    parser.add_argument("words", nargs="*")
    for name in ("--json", "--verbose"):
        parser.add_argument(name, action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    if command == "run":
        for name in ("--folder", "--model", "--effort"):
            parser.add_argument(name)
    if command in ("run", "wait", "send"):
        parser.add_argument("--timeout")
    if command in ("run", "send"):
        parser.add_argument("--no-wait", action="store_true")
    if command == "sessions":
        parser.add_argument("-n", type=int, default=20)
    if command == "events":
        parser.add_argument("--once", action="store_true")
    try:
        argv = [os.fsencode(word).decode("utf-8") for word in argv]
    except UnicodeError:  # It could not be sent, and with "?" in it, it is another text.
        raise usage_error(command, "命令行里有不是 UTF-8 的文字。")
    # Options may stand anywhere, also between two targets.
    return parser.parse_intermixed_args(argv)


def open_streams():
    """Output must not fail when the work is done: its conclusion would be lost."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:  # The caller closed it, as `2>&-` does.
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        elif hasattr(stream, "reconfigure"):  # The locale may know fewer characters.
            stream.reconfigure(errors="backslashreplace")


def main(command, argv):
    open_streams()
    args = read_args(command, argv)
    cli.JSON_MODE = args.json or cli._env_truthy("PAIHUO_JSON")  # A text may be "--json".
    try:
        return print_help() if args.help else COMMANDS[command](args)
    except BrokenPipeError:
        # `paihuo show … | head`: the reader has what it wanted. Nobody hears us now.
        nobody = os.open(os.devnull, os.O_WRONLY)
        for stream in (1, 2):
            os.dup2(nobody, stream)
        # But a wait that was cut off is no "all done".
        return cli.EXIT_ERROR if command in ("run", "wait", "send") else cli.EXIT_OK
