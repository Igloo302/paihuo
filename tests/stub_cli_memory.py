#!/usr/bin/env python3
"""A CLI that remembers.

argv: STATE_DIR --rights read [--new ID | --resume ID] PROMPT

It keeps every conversation in STATE_DIR/<id>.json and writes JSON lines. Without
--new it makes the id itself and says it in its first line. The first word of the
prompt picks the behaviour.
"""

import os
import sys
import time

import stub_json as json


def say(**fields):
    print(json.dumps(fields), flush=True)


def wait_for(path):
    for _ in range(1500):
        if os.path.exists(path):
            return
        time.sleep(0.02)


def main():
    state, *args = sys.argv[1:]
    with open(os.path.join(state, "calls.log"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    _rights, _read, *args = args
    new = resume = None
    if args[0] == "--new":
        new, args = args[1], args[2:]
    elif args[0] == "--resume":
        resume, args = args[1], args[2:]
    [prompt] = args
    known = []
    if resume:
        path = os.path.join(state, resume + ".json")
        if not os.path.exists(path):
            sys.exit("No conversation found with session ID: " + resume)
        with open(path) as fh:
            known = json.loads(fh.read())
    word, _space, rest = prompt.partition(" ")
    if word in ("sleep", "leave"):
        import signal  # Few need these two, and they take as long as all else at the start.
        import subprocess

    own = resume or new or "thread-%d" % os.getpid()
    if word == "move":
        own = "moved-%d" % os.getpid()

    def remember(text):
        known.append(text)
        with open(os.path.join(state, own + ".json"), "w") as fh:
            fh.write(json.dumps(known))

    remember(prompt)
    if word == "mute":  # It ends before it has said its id.
        sys.exit("no answer")
    say(type="started", thread_id=own)
    if word == "sleep":
        # As a real agent does: the command it runs is in a group of its own.
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )

        def stop(*_args):
            time.sleep(0.1)  # It is not done at once.
            child.kill()
            child.wait()
            remember("(interrupted)")
            sys.exit(0)

        if rest != "by-default":  # Then it relies on what Python does with SIGINT.
            signal.signal(signal.SIGINT, stop)
        try:
            say(child=child.pid)
            time.sleep(30)
        except KeyboardInterrupt:
            stop()
    elif word == "gate":
        say(item={"text": "I look\nat it"})
        wait_for(rest)
    elif word == "fail":
        say(item={"text": "I look at it"})
        say(error={"message": "no credit left"})
        sys.exit("Reading additional input from stdin...")
    elif word == "leave":
        # A child outlives the command and speaks once the gate file is there.
        wait = 'n=0; while [ ! -e "$0" ] && [ $n -lt 300 ]; do n=$((n+1)); sleep 0.05; done; '
        script = wait + 'echo late; echo late >&2; : > "$0.said"'
        subprocess.Popen(["/bin/sh", "-c", script, rest])
    words = "I know: %s\nRESULT: %d turns" % (", ".join(known), len(known))
    say(item={"text": words})
    say(type="completed", usage=1)


if __name__ == "__main__":
    main()
