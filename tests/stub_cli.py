#!/usr/bin/env python3
"""Headless CLI stub: argv[1] picks the behaviour, argv[2] is the prompt."""

import os
import sys
import time

import stub_json as json


def write_bytes(text):
    """Write one byte per character, so a caller can send broken UTF-8."""
    sys.stdout.buffer.write(text.encode("latin-1"))
    sys.stdout.buffer.flush()


def main():
    mode, prompt = sys.argv[1], sys.argv[2]
    if mode == "late-output" or mode.endswith("-child"):
        import subprocess  # Few need it, and it takes as long as all else at the start.

    if mode == "echo":
        print("working\nanswer to " + prompt)
    elif mode == "json":
        print(json.dumps({"out": [{"text": "from json"}]}))
    elif mode == "long":
        for n in range(400):
            print("line %04d %s" % (n, "x" * 40))
    elif mode == "cwd":
        print(os.getcwd())
    elif mode == "fail":
        sys.stderr.write("stub: no credit left\n")
        sys.exit(4)
    elif mode == "sleep":
        print("started", flush=True)
        time.sleep(30)
    elif mode == "argv":
        print(json.dumps(sys.argv[2:]))
    elif mode == "scripted":
        script = json.loads(prompt)
        sys.stdout.write(script.get("out", ""))
        sys.stderr.write(script.get("err", ""))
        sys.stdout.flush()
        time.sleep(script.get("sleep", 0))
        sys.exit(script["code"])
    elif mode == "two-parts":
        gate, before, after = json.loads(prompt)
        sys.stderr.write("stub: warming up\n")
        sys.stderr.flush()
        write_bytes(before)
        for _ in range(1500):
            if os.path.exists(gate):
                break
            time.sleep(0.02)
        write_bytes(after)
    elif mode == "late-output":
        # A child outlives the command and copies the gate file once it is there.
        gate, before = json.loads(prompt)
        print(before, flush=True)
        wait = "n=0; while [ ! -e \"$0\" ] && [ $n -lt 300 ]; do n=$((n+1)); sleep 0.05; done; "
        subprocess.Popen(["/bin/sh", "-c", wait + 'cat "$0"', gate])
    elif mode == "late-child":
        print("parent done", flush=True)
        subprocess.Popen(["/bin/sh", "-c", "sleep 0.2; echo RESULT: from the child"])
    elif mode in ("with-child", "leave-child", "stubborn-child"):
        trap = "trap '' TERM; " if mode == "stubborn-child" else ""
        script = trap + "echo $$; while :; do sleep 0.1; done"
        # The parent says its line only once the child is up.
        child = subprocess.Popen(["/bin/sh", "-c", script], stdout=subprocess.PIPE)
        print(int(child.stdout.readline()), flush=True)
        if mode != "leave-child":
            time.sleep(20)
        print("parent done")


if __name__ == "__main__":
    main()
