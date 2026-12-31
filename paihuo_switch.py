"""`paihuo server`: says which server an installation uses, and switches to the other one and back.

The new server is on trial, so the way back comes first here. What is wrong with an archive is found while the old
server still runs. What a switch changes is kept until the other server has answered, and put back if it does not.
What every start needs of this, such as the Python version in the place of a broken app/, is in paihuo_cli.py, which
loads this module only for this one command.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import tarfile
from types import FrameType
from typing import IO, Any, Callable, Dict, Iterator, List, NamedTuple, NoReturn, Optional, Sequence, Tuple

import paihuo_cli as cli
from paihuo_cli import NEW_SERVER, PYTHON_SERVER, CliError

NAMES = {PYTHON_SERVER: " Python 版服务", NEW_SERVER: "新版服务"}  # As they stand in a sentence.
ISSUES = "https://github.com/Igloo302/paihuo/issues"
WHERE = "README「试用新版服务」"
USAGE = "paihuo server [ts [<压缩包或目录>] | python] [--dir PATH] [--json]"
HELP_TEXT = """用法：%s

  paihuo server              看用的是哪个服务
  paihuo server ts <压缩包>  换成新版（TypeScript，试用中）；也可以写解压后的目录
  paihuo server ts           换过一次以后，不用再写压缩包
  paihuo server python       换回 Python 版

换的时候服务会重启，正在做的任务会停下。端口、服务名、你加的变量、密钥、配置和会话都不变。
另一个服务起不来时，会自动恢复原样。说明见 README「试用新版服务」。""" % USAGE

# The folder in each archive of ts/pack, and what it calls the program.
ARCHIVE_FOLDER = "paihuo"
ARCHIVE_PROGRAM = "node"
NEEDED = (cli.APP_CODE, "RUNTIME")  # And one of the two names of the program.
ARCHIVE_NAME = re.compile(r"paihuo-((?:darwin|linux)-(?:arm64|x64))")
SUMS = "SHA256SUMS"
CPUS = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}
NOT_YET = ".new"  # Of a file or folder that gets its name later.
KILL_AFTER_SEC = 30  # The server that runs may need a while to end its tasks. launchd kills it after 20 seconds.
TARGETS_SEC = 10  # The Python server waits 5 seconds for its nodes before it answers.
MOST_BYTES = 1 << 30  # The new server has about 130 MB.

# A file of the new server: its path in app/, whether it is a program, how many bytes it has, and these.
Packed = Tuple[str, bool, int, IO[bytes]]


def main(_command: str, argv: Sequence[str]) -> int:
    args = read_args(argv)
    if args.help:
        if cli.JSON_MODE:
            cli.emit_json({"ok": True, "command": "help", "usage": HELP_TEXT})
        else:
            cli.say(HELP_TEXT)
        return cli.EXIT_OK
    folder = cli.resolve_dir(args.dir)
    cli._require_paihuo_py(folder)
    if not args.words:
        return show(folder)
    server, *sources = args.words
    if server not in NAMES or len(sources) > (server == NEW_SERVER) or "" in sources:
        raise usage_error("看不懂：%s。" % " ".join(args.words))
    with cli.only_one_switch(folder, switching=True):
        return switch(folder, server, *sources)


def read_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="paihuo server", add_help=False, allow_abbrev=False)

    def refuse(message: str) -> NoReturn:
        raise usage_error("命令行参数有误：%s" % message)

    parser.error = refuse  # type: ignore[method-assign]
    parser.add_argument("words", nargs="*")
    parser.add_argument("--dir")
    for name in ("--json", "--verbose"):  # paihuo_cli.py has looked at them already.
        parser.add_argument(name, action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    return parser.parse_intermixed_args(list(argv))


def usage_error(message: str, *hints: str) -> CliError:
    return CliError(message, [*hints, "用法：" + USAGE], code="invalid_args")


def show(folder: str) -> int:
    fields = cli.server_fields(folder, look=True)  # Empty as long as nobody wants the new one.
    server, note = fields.get("server", PYTHON_SERVER), fields.get("server_note")
    about = describe(folder, server)
    if cli.JSON_MODE:
        chosen, running = cli.chosen_server(folder), cli.is_lock_held(folder)
        said = {"install_dir": folder, "chosen": chosen, "running": running, "server_note": note}
        cli.emit_json({"ok": True, "command": "server", **about, **said})
        return cli.EXIT_OK
    if server:
        cli.say("[OK] 用的是%s。" % in_words(about))
    if note:
        cli.say("[!] %s" % note)
    elif server == NEW_SERVER:
        cli.say("     它还在试用。换回来：paihuo server python")
    else:
        cli.say("     想试用新版：paihuo server ts <压缩包>，说明见 %s" % WHERE)
    return cli.EXIT_OK


def describe(folder: str, server: object) -> Dict[str, Any]:
    """{server, version, node}, with None for what nobody can tell."""
    if server is None:
        return {"server": None, "version": None, "node": None}
    if server == NEW_SERVER:
        app, _problem = cli.look_at_app(os.path.join(folder, cli.APP_FOLDER))
        return {"server": server, "version": app.get("version"), "node": app.get("node")}
    with open(os.path.join(folder, "paihuo.py"), encoding="utf-8", errors="replace") as fh:
        found = re.search(r'^VERSION = "([^"]+)"', fh.read(), re.M)
    return {"server": server, "version": found and found.group(1), "node": None}


def in_words(about: Dict[str, Any]) -> str:
    more = [about["version"], about["node"] and "Node " + about["node"]]
    return NAMES[about["server"]] + "（%s）" % "，".join(filter(None, more)) if any(more) else NAMES[about["server"]]


# The switch


class Before(NamedTuple):
    """An installation as it was before a switch: how to start its server again, and all that a switch changes."""

    folder: str
    port: int
    label: str
    python_bin: str
    bin_path: Optional[str]
    mode: str
    path: Optional[str]  # The PATH of the service; None for that of this terminal.
    running: bool
    meta: Optional[bytes]  # service.json
    service_file: Tuple[str, Optional[bytes]]  # Its path, or "" for a plain process.

    @property
    def start(self) -> Dict[str, Any]:
        """The arguments for a start that changes nothing but the server."""
        names = ("port", "label", "python_bin", "bin_path")
        more = {"install_dir": self.folder, "no_service": self.mode == "background", "service_path": self.path}
        return dict({name: getattr(self, name) for name in names}, **more)


def look_before(folder: str) -> Before:
    """The port, the label and the PATH are those of the last start, whatever this terminal has in its variables."""
    meta = cli.read_service_meta(folder)
    port = cli.effective_port(folder, meta.get("port"))
    label = cli.effective_label(folder, str(meta["label"]) if meta.get("label") else None)
    python_bin = str(meta.get("python") or "")
    if not os.path.isfile(python_bin):
        python_bin = cli.default_python_bin()
    bin_path = str(meta["bin_path"]) if meta.get("bin_path") else None
    mode, _note = cli.choose_service_mode(no_service=meta.get("mode") == "background")
    places = {"launchd": cli.launchd_plist_path, "systemd": cli.systemd_unit_path}
    service_file = places[mode](label, home=cli.default_home()) if mode in places else ""
    path = cli.last_written(folder).get("path") if service_file else None
    return Before(
        folder=folder,
        port=port,
        label=label,
        python_bin=python_bin,
        bin_path=bin_path,
        mode=mode,
        path=str(path) if path else None,
        running=cli.is_lock_held(folder),
        meta=read_if_there(cli.service_meta_path(folder)),
        service_file=(service_file, read_if_there(service_file)),
    )


def switch(folder: str, server: str, source: Optional[str] = None) -> int:
    app, fresh = os.path.join(folder, cli.APP_FOLDER), os.path.join(folder, cli.APP_FOLDER + NOT_YET)
    if source is None:
        bring_back(folder)
        problem = cli.look_at_app(app)[1] if server == NEW_SERVER else ""
        if problem:
            what = "没有可以用的新版服务（%s）" % problem if os.path.lexists(app) else "安装目录里没有新版服务"
            raise usage_error(what + "，请写上压缩包。", "压缩包从哪里来，见 %s。" % WHERE)
        # Of a switch that was broken off nobody knows what runs now.
        if server == cli.started_server(folder) and not cli.read_service_meta(folder).get("switching"):
            if server != cli.chosen_server(folder):  # The Python version is there already, in the place of the new one.
                forget_new_server(folder)
            return tell(folder, "unchanged", server)
    else:
        source = os.path.abspath(os.path.expanduser(source))
        check_places(app, fresh, source)
    before = look_before(folder)
    if before.running and is_from_a_terminal(before):
        hints = ["它多半在某个终端里（paihuo serve 或 python3 paihuo.py）：在那里按 Ctrl-C，再试一次。"]
        raise CliError("正在运行的服务不是 paihuo start 启动的，这里停不了它。什么都没有改动。", hints, code="started_by_hand")
    try:
        is_checked = prepare(fresh, source) if source else None
        cli.init_config(folder, python_bin=before.python_bin)
        is_plain = before.mode == "background"
        cli._check_service_file(folder, before.label, before.python_bin, before.port, is_plain, server, before.path)
        return change(before, server, fresh if source else None, is_checked)
    finally:
        discard(fresh, must=False)


def is_from_a_terminal(before: Before) -> bool:
    """Whether neither the system nor a pid file knows the server that runs. Then nobody can stop it from here."""
    pid = cli.read_pid_file(before.folder)
    if pid is not None and cli.pid_looks_like_paihuo(pid, before.folder):
        return False
    if before.service_file[1] is None:
        return True
    if before.mode == "launchd":
        done = cli._ask_manager(["launchctl", "print", "%s/%s" % (cli._launchd_domain(), before.label)])
        return done is not None and done.returncode == 113  # "Could not find service"
    done = cli._ask_manager(["systemctl", "--user", "is-active", before.label + ".service"])
    # One that is "deactivating" still runs. "activating" waits for its next start.
    return done is not None and done.stdout.strip() in ("inactive", "failed", "unknown", "activating")


class Breaks:
    """While a switch is under way, `kill` and a terminal that is closed are like Ctrl-C: all is put back.

    Only the first one counts: the second one would leave no server at all. They are not ignored in the way of the
    system, because the server that starts meanwhile would inherit that.
    """

    def __init__(self) -> None:
        self.count = True
        self.usual: Dict[int, Any] = {}

    def __enter__(self) -> "Breaks":
        for number in cli.BREAKS:
            if signal.getsignal(number) != signal.SIG_IGN:  # That is nohup.
                self.usual[number] = signal.signal(number, self.take)
        return self

    def take(self, _number: int, _frame: Optional[FrameType]) -> None:
        if self.count:
            self.count = False
            raise KeyboardInterrupt

    def __exit__(self, *_exc: object) -> None:
        for number, handler in self.usual.items():
            signal.signal(number, handler)


def change(before: Before, server: str, fresh: Optional[str], is_checked: Optional[bool]) -> int:
    """From here on something can go wrong while no server runs, so all of it can be taken back."""
    folder = before.folder
    targets = target_ids(before) if server == NEW_SERVER else []
    tasks = running_tasks(folder) if before.running else 0
    if before.running:
        ending = "正在做的 %d 个任务会停下" % tasks if tasks else "现在没有正在做的任务"
        cli.say("正在换成%s：服务会重启，%s ..." % (NAMES[server], ending))
    registry = copy = None
    has_begun = False
    with Breaks() as breaks:
        try:
            note_switch(folder, server)
            has_begun = True
            end_server(before, KILL_AFTER_SEC)
            registry = read_if_there(registry_path(folder))
            copy = keep_registry(folder, registry) if server == NEW_SERVER else None
            if fresh:
                swap_in(folder, fresh)
            started = cli.start_server(**before.start, server=server, chosen=server)
            if copy:
                os.rename(copy + NOT_YET, copy)
            breaks.count = False  # It is done, and Ctrl-C cannot take it back any more.
        except (Exception, KeyboardInterrupt) as exc:
            breaks.count = False
            if not has_begun:
                with contextlib.suppress(OSError):
                    restore(cli.service_meta_path(folder), before.meta)
                raise
            trouble = put_back(before, fresh, registry, copy)
            if isinstance(exc, KeyboardInterrupt) and not trouble:
                raise
            raise failure(folder, server, exc, trouble) from exc
        discard(old_app(folder), must=False)
        mode, fallback_note, service_note, _health, ids = started
        missing = [name for name in targets if name not in ids] if targets is not None and ids else None
        return tell(
            folder,
            "switched",
            server,
            port=before.port,
            http_url="http://127.0.0.1:%d" % before.port,
            mcp_url="http://127.0.0.1:%d/mcp" % before.port,
            service_mode=mode,
            service_fallback=fallback_note,
            service_note=service_note,
            ended_tasks=tasks,
            registry_copy=copy,
            sum_checked=is_checked,
            target_ids=ids,
            missing_targets=missing if server == NEW_SERVER else [],
        )


def note_switch(folder: str, server: str) -> None:
    """Say in service.json that a switch is under way. The next start writes the file anew, without that.

    If this command is killed, everybody can see that the file may not say the truth. And if the disk is full, it is
    found here, while the old server still runs.
    """
    try:
        cli.write_service_meta(folder, dict(cli.read_service_meta(folder), switching=server))
    except OSError as exc:
        hints = ["看看磁盘还有没有空间，以及这个目录能不能写：%s。" % folder]
        detail = exc.strerror or type(exc).__name__
        raise CliError("写不了 service.json，所以没有换。什么都没有改动。", hints, detail, "folder_unwritable") from exc


def tell(folder: str, status: str, server: str, **more: Any) -> int:
    about, running = describe(folder, server), cli.is_lock_held(folder)
    if cli.JSON_MODE:
        fields = {"status": status, "chosen": server, "running": running, "install_dir": folder, "server_note": None}
        cli.emit_json({"ok": True, "command": "server", **about, **fields, **more})
        return cli.EXIT_OK
    if status == "unchanged":
        cli.say("[OK] 用的已经是%s，%s。" % (in_words(about), "没有重启" if running else "现在没有运行（paihuo start）"))
        return cli.EXIT_OK
    for note in filter(None, (more["service_fallback"], more["service_note"])):
        cli.say("[!] " + note)
    cli.say("[OK] 已换成%s：%s（%s）" % (in_words(about), more["http_url"], cli._mode_label(more["service_mode"])))
    if more["registry_copy"]:
        cli.say("     换之前的会话记录存了一份：%s" % more["registry_copy"])
    missing = more["missing_targets"]
    if missing is None:
        cli.say("[!] 没能查到会少哪些目标，见 %s" % WHERE)
    # The others may only be on a machine that has not answered just now, or in a Vibe Island that is slow.
    bridges = [name for name in missing or () if name.partition(":")[0] in cli.EXPERIMENTAL_KINDS]
    others = [name for name in missing or () if name not in bridges]
    if bridges:
        cli.say("[!] 这些目标新版还不支持：%s" % "、".join(bridges))
    if others:
        cli.say("[!] 这些目标这次没有列出来，可能是刚才没有回答：%s。过一会儿再看：paihuo scan" % "、".join(others))
    if server == NEW_SERVER:
        cli.say("     换回来：paihuo server python。发现问题请告诉我们：%s" % ISSUES)
    return cli.EXIT_OK


def failure(folder: str, server: str, exc: BaseException, trouble: str) -> CliError:
    """What the user is told when all is as it was, or nearly."""
    said = "中途按了 Ctrl-C，或者命令被终止了。" if isinstance(exc, KeyboardInterrupt) else str(exc)
    known = exc if isinstance(exc, CliError) else CliError(said or type(exc).__name__)
    fields = cli.server_fields(folder)
    note = fields.get("server_note")  # Python may have started in the place of a server that is gone.
    detail = "\n".join(filter(None, (known.message, known.detail, trouble and "恢复时出错：" + trouble, note)))
    after = "恢复原样时也出了问题，请运行 paihuo doctor" if trouble else "已经恢复原样"
    hints = known.hints + ["是新版的问题时，请把上面的详情发到 %s。" % ISSUES] if server == NEW_SERVER else known.hints
    now = {"server": fields.get("server", PYTHON_SERVER), "running": cli.is_lock_held(folder), "server_note": note}
    return CliError("没有换成%s，%s。" % (NAMES[server], after), hints, detail, "switch_failed", now)


def end_server(before: Before, kill_after: float, mode: Optional[str] = None) -> None:
    cli._stop_current(before.folder, explicit_label=before.label, mode=mode, kill_after=kill_after)
    if cli.is_lock_held(before.folder):
        raise CliError("有一个服务进程一直没有退出。", ["看它在做什么：paihuo logs。"], code="stop_failed")


def put_back(before: Before, fresh: Optional[str], registry: Optional[bytes], copy: Optional[str]) -> str:
    """Everything as it was. Returns what has gone wrong there, or "".

    Whatever that is, such as a full disk: the old server has to be started in any case.
    """
    folder, trouble = before.folder, []

    def attempt(step: Callable[..., object], *args: object) -> None:
        try:
            step(*args)
        except Exception as exc:
            trouble.append(cli.why_not_started(exc))

    with contextlib.suppress(OSError):  # The terminal may be gone.
        cli.say("正在恢复原样 ...")
    attempt(end_server, before, cli.SICK_SERVER_SEC, before.mode)
    if fresh:
        attempt(swap_out, folder, fresh)
    attempt(restore, cli.service_meta_path(folder), before.meta)
    if registry is not None:
        attempt(restore, registry_path(folder), registry)  # A server that does not answer may have written anything.
    for path in (registry_copy(folder) + NOT_YET, copy):  # The next switch is the first one.
        if path:
            attempt(discard, path)
    attempt(start_again, before)
    return "；".join(trouble)


def start_again(before: Before) -> None:
    """The old server with its service file, byte for byte. If it was not running, only the file comes back."""
    path, content = before.service_file
    if not before.running:
        if path:
            restore(path, content)
        return
    if content is not None:
        if before.mode == "launchd":
            cli._restore_launchd(path, before.label, content)
        else:
            cli._restore_systemd_unit(path, before.label, True, content)
        with contextlib.suppress(CliError):
            cli.wait_until_healthy(before.folder, before.port)
            return
        # It ran, but cannot start any more: somebody may have deleted its app/. Then Python has to do it.
        end_server(before, cli.SICK_SERVER_SEC, before.mode)
    cli._start_and_verify(**before.start)


def forget_new_server(folder: str) -> None:
    meta = cli.read_service_meta(folder)
    cli.write_service_meta(folder, {name: meta[name] for name in meta if name not in ("server", "fallback")})


# Files


def read_if_there(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def restore(path: str, content: Optional[bytes]) -> None:
    if read_if_there(path) == content:
        return
    if content is not None:
        cli.atomic_write(cli._service_file_target(path), content, mode=0o600)
    else:
        os.unlink(path)


def registry_path(folder: str) -> str:
    return os.path.join(folder, "registry.json")


def registry_copy(folder: str) -> str:
    return registry_path(folder) + ".before-ts"


def keep_registry(folder: str, registry: Optional[bytes]) -> Optional[str]:
    """Copy the sessions once, before the new server writes there for the first time. Returns the path of a new copy.

    It gets this name after the switch. Until then it has another one: if the switch is killed, Python may go on, and
    the next switch needs a new copy.
    """
    copy = registry_copy(folder)
    if registry is None or os.path.exists(copy):
        return None
    cli.atomic_write(copy + NOT_YET, registry, mode=0o600)
    return copy


def running_tasks(folder: str) -> int:
    """How many turns end with the service. Those in Vibe Island go on, and have no `activity` here."""
    try:
        sessions = json.loads((read_if_there(registry_path(folder)) or b"{}").decode("utf-8"))["sessions"].values()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0
    entries = [entry for entry in sessions if isinstance(entry, dict)]
    return sum(entry.get("activity") == "processing" and not entry.get("expired") for entry in entries)


def target_ids(before: Before) -> Optional[List[str]]:
    """What the server that runs can do, or None if it cannot be asked or does not answer."""
    if not before.running:
        return None
    try:
        key = cli.read_api_key(before.folder)
    except CliError:
        return None
    status, targets = cli.http_get_json(before.port, "/targets", key=key, timeout=TARGETS_SEC)
    return cli.extract_target_ids(targets) if status == 200 else None


def old_app(folder: str) -> str:
    return os.path.join(folder, cli.APP_FOLDER + ".old")


def bring_back(folder: str) -> None:
    """A switch that was killed between the two steps of swap_in() has left only the old app/, under its other name."""
    app = os.path.join(folder, cli.APP_FOLDER)
    if os.path.isdir(old_app(folder)) and not os.path.lexists(app):
        os.rename(old_app(folder), app)


def swap_in(folder: str, fresh: str) -> None:
    """By renaming only: a program that is written over while it runs is killed by macOS."""
    app = os.path.join(folder, cli.APP_FOLDER)
    if os.path.lexists(app):
        os.rename(app, old_app(folder))
    os.rename(fresh, app)


def swap_out(folder: str, fresh: str) -> None:
    """The other way round, also if only the first step was done."""
    app = os.path.join(folder, cli.APP_FOLDER)
    if not os.path.lexists(fresh):
        os.rename(app, fresh)
    if os.path.lexists(old_app(folder)):
        os.rename(old_app(folder), app)


def discard(path: str, must: bool = True) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=not must)
    elif os.path.lexists(path):
        os.unlink(path)


# Archives


def refusal(why: str, detail: str = "", hints: Sequence[str] = ()) -> CliError:
    return CliError("这个新版服务用不了：%s。什么都没有改动。" % why, hints, detail, "bad_archive")


def check_places(app: str, fresh: str, source: str) -> None:
    """Nothing that belongs to somebody else is deleted, nor what is to be read."""
    found = os.listdir(app) if os.path.isdir(app) else []
    is_ours = os.path.isdir(app) and (not found or bool({cli.APP_PROGRAM, *NEEDED} & set(found)))
    if os.path.lexists(app) and not is_ours:
        hints = ["把它移到别处，再试一次。"]
        raise CliError("%s 不是 paihuo 放的，没有动它。" % app, hints, code="app_not_ours")
    if (os.path.realpath(source) + os.sep).startswith(os.path.realpath(fresh) + os.sep):
        raise refusal("%s 是换服务时临时用的目录" % fresh, hints=["把它移到别处，再试一次。"])


def prepare(fresh: str, source: str) -> Optional[bool]:
    """Put the new server from an archive or a folder into `fresh`, if it is fine.

    Returns whether the sum of the archive was checked; None for a folder.
    """
    here, unchecked = this_platform(), None
    cli.say("检查 %s ..." % source)
    try:
        discard(fresh)  # Something that was killed may have left it.
        if os.path.isdir(source):
            unpack(files_in_folder(source), fresh)
        elif not os.path.isfile(source):  # What comes through a pipe cannot be read twice.
            raise refusal("找不到 %s" % source)
        else:
            named = ARCHIVE_NAME.search(os.path.basename(source))
            if named and named.group(1) != here:
                raise wrong_platform(named.group(1), here)
            with open(source, "rb") as packed:
                unchecked = check_sum(source, packed)
                packed.seek(0)
                unpack(files_in_archive(packed), fresh)
    except CliError:
        raise
    except Exception as exc:  # Which one depends on what is wrong with it, and on the version of Python.
        hints = ["可能没有下载完整：重新下载，或换成同名的 .tar.gz。", "也看看磁盘还有没有空间。"]
        raise refusal("没能解压", ("%s: %s" % (type(exc).__name__, exc))[:500], hints) from exc
    missing = missing_in(fresh)
    if missing:
        raise refusal("缺少 %s" % "、".join(missing))
    about, problem = cli.look_at_app(fresh)
    if problem:
        raise refusal(problem)
    if about["platform"] != here:
        raise wrong_platform(about["platform"], here)
    cli.say("[OK] 新版服务 %s（Node %s）能在这台电脑上启动" % (about["version"], about["node"]))
    if unchecked:
        cli.say("[!] 没有核对压缩包的校验值：%s" % unchecked)
    discard(old_app(os.path.dirname(fresh)))  # Only now: it may have been the source.
    return None if unchecked is None else not unchecked


def missing_in(folder: str) -> List[str]:
    """What is not there, by its name in the archives. In app/, the program has another one."""
    is_program = any(os.path.isfile(os.path.join(folder, name)) for name in (ARCHIVE_PROGRAM, cli.APP_PROGRAM))
    others = [name for name in NEEDED if not os.path.isfile(os.path.join(folder, name))]
    return others if is_program else [ARCHIVE_PROGRAM] + others


def wrong_platform(found: str, here: str) -> CliError:
    right = "paihuo-%s.tar.xz" % here
    hint = "请换成 %s。" % right if ARCHIVE_NAME.match(right) else "还没有给这种电脑的新版服务。"
    return refusal("它是给 %s 的，这台电脑是 %s" % (found, here), hints=[hint])


def this_platform() -> str:
    """As the archives are named, such as darwin-arm64."""
    system, machine = platform.system().lower(), platform.machine().lower()
    cpu = CPUS.get(machine, machine)
    if (system, cpu) == ("darwin", "x64"):
        # A Python for Intel says that on Apple silicon too.
        question = ["/usr/sbin/sysctl", "-n", "hw.optional.arm64"]
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            done = subprocess.run(question, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
            cpu = "arm64" if done.stdout.strip() == "1" else cpu
    return "%s-%s" % (system, cpu)


def check_sum(path: str, packed: IO[bytes]) -> str:
    """Refuse an archive if SHA256SUMS next to it has another sum for it. Returns why nothing was compared, or ""."""
    listed = read_if_there(os.path.join(os.path.dirname(path), SUMS))
    if listed is None:
        return "旁边没有它的 %s" % SUMS
    text = listed.decode("utf-8", "replace")
    rows = re.findall(r"^([0-9a-fA-F]{64}) [ *](\S.*?)\s*$", text, re.M)
    rows += [(found, name) for name, found in re.findall(r"^SHA256 \((.+)\) = ([0-9a-fA-F]{64})\s*$", text, re.M)]
    digest = hashlib.sha256()
    for piece in iter(lambda: packed.read(1 << 20), b""):
        digest.update(piece)
    if digest.hexdigest() in [found.lower() for found, _name in rows]:
        return ""
    names = [os.path.basename(name) for _found, name in rows]
    if any(name == os.path.basename(path) or name.startswith("paihuo") for name in names):
        raise refusal("它和旁边的 %s 对不上，可能没有下载完整" % SUMS)
    return "旁边的 %s 里没有它" % SUMS  # The list of something else.


def files_in_archive(packed: IO[bytes]) -> Iterator[Packed]:
    with tarfile.open(fileobj=packed, mode="r:*") as tar:
        for entry in tar:
            top, *parts = entry.name.split("/")
            if top != ARCHIVE_FOLDER or not parts and not entry.isdir() or {"", ".", ".."} & set(parts):
                raise refusal("%s 不在 %s/ 里" % (json.dumps(entry.name), ARCHIVE_FOLDER))
            if entry.isdir():
                continue
            data = tar.extractfile(entry) if entry.isreg() else None
            if data is None:
                raise refusal("%s 不是普通文件" % json.dumps(entry.name))
            yield "/".join(parts), bool(entry.mode & stat.S_IXUSR), entry.size, data
        # A .tar.gz has its own sum at the very end, and it is compared only when somebody reads as far as that.
        while tar.fileobj.read(1 << 20):
            pass


def files_in_folder(source: str) -> Iterator[Packed]:
    archives = [os.path.join(source, "paihuo-%s.tar.%s" % (this_platform(), end)) for end in ("xz", "gz")]
    inner = os.path.join(source, ARCHIVE_FOLDER)
    if not os.path.isfile(os.path.join(source, cli.APP_CODE)) and os.path.isdir(inner):
        source = inner  # Somebody has unpacked the archive there.
    missing = missing_in(source)
    if missing:
        hints = ["给这台电脑的压缩包就在里面：paihuo server ts %s" % shlex.quote(path) for path in archives if os.path.isfile(path)]
        hints = hints[:1] or ["要写的是 %s，或者它解压后的目录。" % os.path.basename(archives[0])]
        raise refusal("%s 里缺少 %s" % (source, "、".join(missing)), hints=hints)

    def stop_at(error: OSError) -> NoReturn:
        raise error

    for place, folders, names in os.walk(source, onerror=stop_at):
        for name in folders + names:
            path = os.path.join(place, name)
            found = os.lstat(path)
            mode = found.st_mode
            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise refusal("%s 不是普通文件" % path)
            if stat.S_ISREG(mode):
                with open(path, "rb") as data:
                    yield os.path.relpath(path, source), bool(mode & stat.S_IXUSR), found.st_size, data


def unpack(files: Iterator[Packed], fresh: str) -> None:
    os.mkdir(fresh)
    left = MOST_BYTES
    for name, is_program, size, data in files:
        left -= size
        if left < 0:  # It must not fill the disk of the server that still runs.
            raise refusal("解压后超过 %d MB，它不是新版服务" % (MOST_BYTES >> 20))
        if name == ARCHIVE_PROGRAM:
            name, is_program = cli.APP_PROGRAM, True
        path = os.path.join(fresh, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # O_EXCL: no file is written twice, and nothing goes through a link.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755 if is_program else 0o644)
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(data, out, 1 << 20)
