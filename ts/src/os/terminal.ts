/**
 * Runs a command that may expect a terminal (PTY), matching run_in_terminal() in paihuo.py.
 *
 * A small python3 helper owns the PTY pair so zero native addons are needed on macOS or Linux.
 * What the command leaves behind (such as a desktop app) is neither waited for nor ended: after
 * replying over stdout and closing stdout/stderr, the helper keeps draining the master end until
 * no child holds the slave open.
 */

import { spawn } from "node:child_process";

import { describeError, refuseWindows } from "./errors.ts";

/** Matches MAX_CHARS in paihuo.py. */
export const TERMINAL_MAX_CHARS = 6000;

export interface TerminalOptions {
  readonly cwd: string;
  readonly env: Readonly<Record<string, string | undefined>>;
  readonly timeoutSec: number;
  /** Seconds left after `stopSignal` fires (matches A2A_LAST_ANSWER_SEC in paihuo.py). */
  readonly stopSec: number;
  readonly stopSignal?: AbortSignal;
}

export type TerminalResult =
  | { readonly kind: "exit"; readonly code: number; readonly output: string }
  | { readonly kind: "timeout"; readonly output: string }
  | { readonly kind: "error"; readonly error: string };

const PTY_HELPER = String.raw`
import json, os, re, select, signal, subprocess, sys, time

MAX_CHARS = ${TERMINAL_MAX_CHARS}
CODES = r"\r|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[ -/]*[0-~]"

def kill_group(proc):
    def sig(signum):
        try:
            os.killpg(proc.pid, signum)
            return True
        except OSError:
            return False
    sig(signal.SIGTERM)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if proc.poll() is not None and not sig(0):
            return
        time.sleep(0.02)
    sig(signal.SIGKILL)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass

def clean(output):
    return re.sub(CODES, "", output.decode("utf-8", "replace"))

def write_all(fd, data):
    while data:
        data = data[os.write(fd, data):]

def reply(obj):
    write_all(1, (json.dumps(obj) + "\n").encode("utf-8"))
    os.close(1)
    os.close(2)

def read_request():
    buf = b""
    while b"\n" not in buf:
        chunk = os.read(0, 65536)
        if not chunk:
            break
        buf += chunk
    line, _, rest = buf.partition(b"\n")
    return json.loads(line.decode("utf-8")), bool(rest)

def main():
    req, extra = read_request()
    cmd, cwd, env = req["cmd"], req["cwd"], req["env"]
    timeout, stop_sec = req["timeout"], req["stop_sec"]
    stopping = bool(req.get("stopping")) or extra
    ours, its = os.openpty()
    try:
        os.set_blocking(ours, False)
        deadline = time.monotonic() + timeout
        if stopping:
            deadline = min(deadline, time.monotonic() + stop_sec)
        try:
            proc = subprocess.Popen(
                cmd, stdin=its, stdout=its, stderr=its,
                start_new_session=True, cwd=cwd, env=env, close_fds=True,
            )
        except (OSError, ValueError) as exc:
            reply({"kind": "error", "error": str(exc)})
            return
        output = b""
        while True:
            if not stopping:
                ready, _, _ = select.select([0], [], [], 0)
                if ready:
                    stopping = True
                    deadline = min(deadline, time.monotonic() + stop_sec)
            ended = proc.poll() is not None
            late = time.monotonic() > deadline
            try:
                part = os.read(ours, 4096)
            except (BlockingIOError, OSError):
                part = b""
            output = (output + part)[-MAX_CHARS:]
            if late or (ended and not part):
                text = clean(output)
                if ended:
                    reply({"kind": "exit", "code": proc.returncode, "output": text})
                    break
                kill_group(proc)
                reply({"kind": "timeout", "output": text})
                return
            if not part:
                time.sleep(0.02)
    finally:
        os.close(its)
    os.set_blocking(ours, True)
    with open(ours, "rb", buffering=0) as terminal:
        try:
            while terminal.read(4096):
                pass
        except OSError:
            pass

main()
`;

export function runInTerminal(cmd: readonly string[], options: TerminalOptions): Promise<TerminalResult> {
  refuseWindows();
  const { cwd, env, timeoutSec, stopSec, stopSignal } = options;
  const cleanEnv: Record<string, string> = {};
  for (const [name, value] of Object.entries(env)) {
    if (typeof value === "string") cleanEnv[name] = value;
  }
  return new Promise((resolve) => {
    let settled = false;
    let out = "";
    let err = "";
    // Only PATH from our own environment: keeps PYTHONPATH / PYTHONSTARTUP out of the helper.
    const helper = spawn("python3", ["-c", PTY_HELPER], {
      stdio: ["pipe", "pipe", "pipe"],
      env: { PATH: process.env["PATH"] },
    });
    const onStop = (): void => {
      if (settled || !helper.stdin.writable) return;
      helper.stdin.write("stop\n");
      helper.stdin.end();
    };
    const finish = (result: TerminalResult): void => {
      if (settled) return;
      settled = true;
      stopSignal?.removeEventListener("abort", onStop);
      helper.stdin.destroy();
      helper.stdout.destroy();
      helper.stderr.destroy();
      helper.unref();
      resolve(result);
    };
    helper.stdin.on("error", () => undefined);
    helper.stdout.setEncoding("utf8").on("data", (piece: string) => {
      out += piece;
      const lineEnd = out.indexOf("\n");
      if (lineEnd === -1) return;
      try {
        finish(JSON.parse(out.slice(0, lineEnd)) as TerminalResult);
      } catch (error) {
        finish({ kind: "error", error: describeError(error) });
      }
    });
    helper.stderr.setEncoding("utf8").on("data", (piece: string) => {
      err += piece;
    });
    helper.on("error", (error) => {
      finish({ kind: "error", error: describeError(error) });
    });
    helper.on("close", (code) => {
      const detail = err.trim() || `pty helper exited with code ${code ?? "null"}`;
      finish({ kind: "error", error: detail });
    });
    stopSignal?.addEventListener("abort", onStop, { once: true });
    const payload = {
      cmd,
      cwd,
      env: cleanEnv,
      timeout: timeoutSec,
      stop_sec: stopSec,
      stopping: stopSignal?.aborted === true,
    };
    helper.stdin.write(`${JSON.stringify(payload)}\n`);
  });
}
