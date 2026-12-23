#!/usr/bin/env python3
"""Headless CLI stub: argv[1] picks the behaviour, argv[2] is the prompt."""

import json
import os
import sys
import time


def main():
    mode, prompt = sys.argv[1], sys.argv[2]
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


if __name__ == "__main__":
    main()
