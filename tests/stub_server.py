"""Stands in for both servers of paihuo in the tests of `paihuo server`: it has what the command looks at.

    python3 paihuo.py                                      as the Python version is started
    python3 paihuo.mjs --instead-of <folder>/paihuo.py     as the new one is started, or with --version

It adds a line to started.jsonl: which one it is, its arguments, and whether NODE_OPTIONS was set. If there
is a file refuse-python or refuse-ts, it says what is in it and does not start. With hang-python or hang-ts it
comes no further than that either, and only SIGKILL ends it.
"""

import fcntl
import json
import os
import platform
import signal
import socketserver
import sys
from http.server import BaseHTTPRequestHandler

VERSION = "0.1.0"
KIND = "ts" if __file__.endswith(".mjs") else "python"
CPUS = {"aarch64": "arm64", "x86_64": "x64"}


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "paihuo/" + VERSION, ""

    def log_message(self, *_args):
        pass

    def do_GET(self):
        with open("api-key.txt", encoding="utf-8") as fh:
            known = self.headers.get("Authorization") == "Bearer " + fh.read().strip()
        targets = {"targets": [{"id": name} for name in ("acp:both", "%s:only" % KIND)]}
        if self.path == "/health":
            counts = {"island": None, "acp": 1, "nodes": 0}
            status, body = 200, {"status": "ok", "version": VERSION, "targets": counts, "island": "missing"}
        elif not known:
            status, body = 401, {"error": "unauthorized"}
        else:
            status, body = 200, {"exit_code": 0, "stdout": json.dumps(targets)}
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Server(socketserver.TCPServer):
    allow_reuse_address = True  # The next one begins as soon as this one has ended.


def main(words):
    if words == ["--version"]:
        cpu = CPUS.get(platform.machine(), platform.machine())
        print("paihuo %s (Node v24.0.0, %s-%s)" % (VERSION, platform.system().lower(), cpu))
        return
    if KIND == "ts" and "--instead-of" in words:
        os.chdir(os.path.dirname(words[1]))
    with open("started.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps([KIND, words, "NODE_OPTIONS" in os.environ]) + "\n")
    if "--check-plugin" in words:
        print("checked by " + KIND)
        return
    signal.signal(signal.SIGTERM, lambda *_args: os._exit(0))
    if os.path.exists("refuse-" + KIND):
        with open("refuse-" + KIND, encoding="utf-8") as fh:
            raise SystemExit(fh.read())
    if os.path.exists("hang-" + KIND):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while True:
            signal.pause()
    lock = open("paihuo.lock", "a", encoding="utf-8")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    httpd = Server(("127.0.0.1", int(os.environ["PAIHUO_PORT"])), Handler)
    sys.stderr.write("paihuo listening on http://127.0.0.1:%d\n" % httpd.server_address[1])
    httpd.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1:])
