"""Starts Python programs of ours in a fifth of the processor time.

    done = quick.run([script, "targets"], cwd=folder, env=variables)
    proc = quick.start([script], cwd=folder, env=variables, stdout=path)

Nearly all that `python3 paihuo_cli.py targets` needs is the start of Python, its imports and the
compiling of the file, and the tests do that hundreds of times. Here one process has done it once, and
each start is a fork of it. The program is still __main__ in a process of its own, with its own
arguments, variables, folder, streams and exit code. Only the variables that Python itself reads at its
start come too late: with others than those of the tests it is a real start.

As a command it takes a request in each line of stdin, as ts/test/quick.ts writes them, too:

    {"id": 1, "args": ["/x/paihuo.py"], "cwd": "/x", "env": {}, "files": [null, "/x/out", "/x/err"]}

The answers are {"id": 1, "pid": 5}, and at the end {"id": 1, "code": 0}, as Popen has it in `returncode`.
"""

import _imp
import atexit
import contextlib
import importlib
import importlib.machinery
import json
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types

# Python looks at these when it begins, and an answer about them would come too late.
FIXED = re.compile(r"PYTHON(?!DONTWRITEBYTECODE$|PYCACHEPREFIX$)|LANG$|LC_")
IMPORTS = re.compile(rb"^(?:import|from) ([\w.]+)", re.M)
START_SEC = 60  # Until a program is there. It takes some milliseconds.


def fixed(env):
    return {name: value for name, value in env.items() if FIXED.match(name)}


# The process that is forked.


class Known(object):
    """The code of the files that were needed so far. Each test has copies of them in another folder."""

    def __init__(self):
        self.codes = {}  # {the bytes of a file: its code}
        usual = importlib.machinery.SourceFileLoader.source_to_code

        def source_to_code(loader, data, path, **options):
            code = self.codes.get(bytes(data))
            return code and self.moved(code, path) or usual(loader, data, path, **options)

        importlib.machinery.SourceFileLoader.source_to_code = source_to_code

    @staticmethod
    def moved(code, path):
        _imp._fix_co_filename(code, path)  # As Python does with what it finds in __pycache__.
        return code

    def learn(self, path):
        """Compiles a file and those that it imports from its folder, and imports all else that it wants."""
        with open(path, "rb") as fh:
            source = fh.read()
        if source not in self.codes:
            self.codes[source] = compile(source, path, "exec", dont_inherit=True)
            for name in IMPORTS.findall(source):
                name = name.decode("ascii")
                beside = os.path.join(os.path.dirname(path), name + ".py")
                with contextlib.suppress(ImportError):
                    self.learn(beside) if os.path.exists(beside) else importlib.import_module(name)
        return self.codes[source]


def say(**fields):
    os.write(1, json.dumps(fields).encode("ascii") + b"\n")  # So short a line stays in one piece.


def serve(known):
    """Takes the requests, and returns only in a process that is to become a program: (request, its code)."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C ends the tests, and that is the end of this one.
    while True:
        line = sys.stdin.buffer.readline()
        with contextlib.suppress(ChildProcessError):
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        if not line:
            os._exit(0)
        request = json.loads(line)
        try:
            code = known.learn(os.path.join(request["cwd"], request["args"][0]))
        except (OSError, SyntaxError, ValueError):
            code = None
        if os.fork():
            continue
        ready, done = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(ready)
            return dict(request, done=done), code
        os.close(0)  # When the other one is gone, whoever writes to it has to see that.
        os.close(done)
        os.read(ready, 1)  # Until become() closes it. A signal, or the end of the other one, could come too early.
        say(id=request["id"], pid=pid)
        _pid, status = os.waitpid(pid, 0)
        say(id=request["id"], code=-os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status))
        os._exit(0)


def become(request, code):
    """All that Python does before it begins with a program. Returns its code and the names of its __main__."""
    # Tests that a script runs in the background ignore Ctrl-C, and so would their programs.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if request.get("session"):
        os.setsid()
    if request.get("umask") is not None:
        os.umask(request["umask"])
    os.chdir(request["cwd"])
    streams = [sys.stdin, sys.stdout, sys.stderr]
    for number, path in enumerate(request["files"]):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND if number else os.O_RDONLY
        opened = os.open(path or os.devnull, flags, 0o600)
        os.dup2(opened, number)
        os.close(opened)
        usual = {"encoding": streams[number].encoding, "errors": streams[number].errors, "closefd": False}
        streams[number] = open(number, "w" if number else "r", 1 if number == 2 else -1, **usual)
    sys.stdin, sys.stdout, sys.stderr = sys.__stdin__, sys.__stdout__, sys.__stderr__ = streams
    os.close(request["done"])  # From here on it has nothing of the process that was forked.
    ours = fixed(os.environ)  # Without a language, Python itself has put one in.
    os.environ.clear()
    os.environ.update(dict(ours, **request["env"]))
    time.tzset()
    tempfile.tempdir = None  # It has kept the last one.
    sys.dont_write_bytecode = bool(os.environ.get("PYTHONDONTWRITEBYTECODE"))
    sys.argv = request["args"]
    path = os.path.join(request["cwd"], sys.argv[0])
    sys.path[0] = os.path.dirname(os.path.realpath(path))
    main = sys.modules["__main__"] = types.ModuleType("__main__")
    main.__file__ = path
    if code is None:  # Now whoever has asked for it sees why.
        with open(path, "rb") as fh:
            code = compile(fh.read(), path, "exec", dont_inherit=True)
    return Known.moved(code, path), vars(main)


# Those who ask it.


class Forks(object):
    """That process, as the tests of this one see it."""

    one, lock = None, threading.Lock()

    def __init__(self):
        self.fixed = fixed(os.environ)
        self.waiting, self.count = {}, 0
        pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE}
        self.proc = subprocess.Popen([sys.executable, os.path.abspath(__file__)], **pipes)
        self.ear = threading.Thread(target=self.listen, daemon=True)
        self.ear.start()

    def listen(self):
        with self.proc.stdout:
            for line in self.proc.stdout:
                answer = json.loads(line)
                self.waiting[answer.pop("id")].put(answer)
        for answers in list(self.waiting.values()):
            answers.put(None)

    def ask(self, **request):
        """The queue with the answers."""
        with self.lock:
            self.count += 1
            answers = self.waiting[self.count] = queue.Queue()
            try:
                self.proc.stdin.write(json.dumps(dict(request, id=self.count)).encode("ascii") + b"\n")
                self.proc.stdin.flush()
            except BrokenPipeError:
                answers.put(None)
        return answers

    def end(self):
        with contextlib.suppress(BrokenPipeError):
            self.proc.stdin.close()
        self.proc.wait()
        self.ear.join(1)  # A program that goes on may hold it up.

    @classmethod
    def get(cls):
        with cls.lock:
            if cls.one is None:
                cls.one = cls()
                atexit.register(cls.one.end)
            return cls.one


class Process(object):
    """What subprocess.Popen() would give, but only one thread may ask for the end."""

    def __init__(self, **request):
        self.args, self.answers = request["args"], Forks.get().ask(**request)
        self.pid, self.returncode = self.answer(START_SEC)["pid"], None

    def answer(self, timeout):
        try:
            answer = self.answers.get(timeout=timeout)
        except queue.Empty:
            raise subprocess.TimeoutExpired(self.args, timeout) from None
        if answer is None:
            raise ChildProcessError("tests/quick.py has ended")
        return answer

    def poll(self):
        return self.wait(0) if self.returncode is None and not self.answers.empty() else self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = self.answer(timeout)["code"]
        return self.returncode

    def send_signal(self, number):
        if self.poll() is None:
            with contextlib.suppress(ProcessLookupError):  # The news of its end are on their way.
                os.kill(self.pid, number)

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def kill(self):
        self.send_signal(signal.SIGKILL)


def start(args, cwd, env, stdin=None, stdout=None, stderr=None, session=False, umask=None):
    """As Popen([sys.executable] + args). The streams are paths, or None for /dev/null."""
    env = dict(os.environ if env is None else env)
    files = [path and os.path.abspath(path) for path in (stdin, stdout, stderr)]
    if fixed(env) != Forks.get().fixed:
        with contextlib.ExitStack() as stack:
            opened = [stack.enter_context(open(path or os.devnull, "ab" if n else "rb")) for n, path in enumerate(files)]
            streams = dict(zip(("stdin", "stdout", "stderr"), opened))
            more = {} if umask is None else {"umask": umask}
            more["preexec_fn"] = lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)
            return subprocess.Popen([sys.executable] + args, cwd=cwd, env=env, start_new_session=session, **streams, **more)
    return Process(args=list(args), cwd=os.path.abspath(cwd), env=env, files=files, session=session, umask=umask)


def run(args, cwd, env=None, fed=b"", timeout=60):
    """As subprocess.run([sys.executable] + args, input=fed), with both outputs as bytes."""
    with tempfile.TemporaryDirectory(prefix="paihuo-quick-") as folder:
        paths = [os.path.join(folder, name) for name in ("in", "out", "err")]
        for path, text in zip(paths, (fed, b"", b"")):
            with open(path, "wb") as fh:
                fh.write(text)
        proc = start(args, cwd, env, *paths)
        try:
            proc.wait(timeout)
        finally:
            proc.kill()
        said = []
        for path in paths[1:]:
            with open(path, "rb") as fh:
                said.append(fh.read())
    return subprocess.CompletedProcess(args, proc.returncode, *said)


if __name__ == "__main__":
    code, names = become(*serve(Known()))
    exec(code, names)
