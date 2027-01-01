"""Stands in for launchctl, systemctl and journalctl: starts what the service file says.

    python3 stub_service_manager.py launchctl bootstrap gui/501 <plist>

It knows only the calls that paihuo_cli.py makes. The process gets the variables of the
file on top of the environment of the caller, which keeps it away from the real apps.
What it was asked is in tools/asked.txt, each time in one line.
"""

import os
import plistlib
import shlex
import signal
import subprocess
import sys
import time

HERE = os.path.expanduser("~")


def pid_file(name):
    return os.path.join(HERE, "tools", name + ".pid")


def running(name):
    try:
        with open(pid_file(name)) as fh:
            pid = int(fh.read())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def start(name, args, folder, variables):
    if running(name):
        return
    env = dict(os.environ, **variables)
    with open(os.path.join(folder, "stderr.log"), "ab") as log:
        proc = subprocess.Popen(
            args, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
        )
    with open(pid_file(name), "w") as fh:
        fh.write(str(proc.pid))


def stop(name):
    pid = running(name)
    for number, patience in ((signal.SIGTERM, 10), (signal.SIGKILL, 2)):
        deadline = time.monotonic() + patience
        while pid and running(name):
            os.kill(pid, number)
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)


def launchctl(args):
    if args[0] == "bootstrap":
        with open(args[2], "rb") as fh:
            job = plistlib.load(fh)
        start(job["Label"], job["ProgramArguments"], job["WorkingDirectory"], job["EnvironmentVariables"])
    elif args[0] == "bootout":
        stop(args[1].rsplit("/", 1)[1])


def unit(name):
    """The last value of every key, and the variables of all Environment= lines."""
    found, variables = {}, {}
    with open(os.path.join(HERE, ".config", "systemd", "user", name), encoding="utf-8") as fh:
        for line in fh.read().splitlines():
            key, _, value = line.partition("=")
            value = value.replace("%%", "%")
            found[key] = value
            if key == "Environment":
                variables.update(word.split("=", 1) for word in shlex.split(value))
    return found, variables


def systemctl(args):
    verb, name = args[1], args[-1]
    if verb in ("stop", "disable", "restart"):
        stop(name)
    if verb == "restart" or args[1:3] == ["enable", "--now"]:
        found, variables = unit(name)
        start(name, shlex.split(found["ExecStart"]), found["WorkingDirectory"], variables)


if __name__ == "__main__":
    with open(os.path.join(HERE, "tools", "asked.txt"), "a", encoding="utf-8") as asked:
        asked.write(" ".join(sys.argv[1:]) + "\n")
    {"launchctl": launchctl, "systemctl": systemctl}.get(sys.argv[1], lambda args: None)(sys.argv[2:])
