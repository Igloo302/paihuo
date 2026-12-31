import assert from "node:assert/strict";
import type { ChildProcess } from "node:child_process";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { systemClock, within } from "../src/os/clock.ts";
import { openPrivate } from "../src/os/files.ts";
import { CHILD_WAIT_MS, byLines, keepFirst } from "../src/os/output.ts";
import type { Reader } from "../src/os/output.ts";
import { Agent, Agents, INTERRUPT_MS, TERMINATE_MS, WRITE_MS, exitNumber } from "../src/os/process.ts";
import type { AgentCommand, AgentEnd } from "../src/os/process.ts";
import { PYTHON, folder, helper, python, until, vectors, workedMs } from "./help.ts";

const nobodyReads: Reader = () => undefined;
const root = process.getuid?.() === 0;
/** Goes on for a minute, whatever it is told. It has an end, because a test run may be killed. */
const GOES_ON = "n=0; while [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done";

function shell(script: string, more: Partial<AgentCommand> = {}): AgentCommand {
  const base = { command: "/bin/sh", args: ["-c", script], folder: "/", env: process.env };
  return { ...base, input: "none", output: nobodyReads, errors: nobodyReads, ...more };
}

/** Starts one that has to start. It is ended after the test, whatever happens. */
async function started(t: TestContext, command: AgentCommand, agents = new Agents()): Promise<Agent> {
  t.after(() => agents.endAll());
  const { agent, reason } = await agents.start(command);
  assert.ok(agent !== null, reason ?? "");
  t.after(() => agent.end());
  return agent;
}

/** What an agent has written, and how it has ended. */
async function output(t: TestContext, command: AgentCommand): Promise<readonly [string, AgentEnd]> {
  const all = keepFirst(50_000_000);
  const agent = await started(t, { ...command, output: all.read, errors: all.read });
  const end = await agent.ended;
  return [all.kept().bytes.toString(), end];
}

/** The lines of an output as they come. */
function lines(): { readonly read: Reader; next(): Promise<string>; readonly all: string[] } {
  const all: string[] = [];
  let seen = 0;
  const read = byLines(1_000_000, (line) => void all.push(line.toString()));
  const next = async (): Promise<string> => {
    await until(`line ${seen + 1}`, () => all.length > seen);
    seen += 1;
    return all[seen - 1] ?? "";
  };
  return { read, next, all };
}

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

test("the limits are those of paihuo.py", () => {
  const { limits } = vectors;
  const own = { INTERRUPT_MS, TERMINATE_MS, CHILD_WAIT_MS, WRITE_MS };
  assert.deepEqual(own, {
    INTERRUPT_MS: limits.CLI_INTERRUPT_SEC * 1000,
    TERMINATE_MS: limits.forced_after_sec * 1000,
    CHILD_WAIT_MS: limits.CLI_CHILD_WAIT_SEC * 1000,
    WRITE_MS: limits.ACP_WRITE_SEC * 1000,
  });
});

describe("start", () => {
  test("arguments, folder, environment and input arrive as they are", async (t) => {
    const place = folder(t);
    const script = `
import os, sys
print([sys.argv[1:], os.getcwd(), os.environ.get("X"), "HOME" in os.environ, sys.stdin.read()])`;
    const args = ["-c", script, "", " a b ", "派活\n$HOME", "-x"];
    const library = process.env["LD_LIBRARY_PATH"]; // The Python of a CI may need it.
    const env = { PATH: process.env["PATH"], LD_LIBRARY_PATH: library, X: "é", PYTHONUTF8: "1" };
    const command = { command: PYTHON, args, folder: place, env };
    const [said, end] = await output(t, { ...shell(""), ...command, input: { text: "two\nlines" } });
    assert.equal(said, `[['', ' a b ', '派活\\n$HOME', '-x'], '${place}', 'é', False, 'two\\nlines']\n`);
    assert.deepEqual(end, { exit: 0, fault: null, cutOff: false });
  });

  test("a session and a group of its own, without a terminal", async (t) => {
    const script = `
import os
try: tty = os.open("/dev/tty", os.O_RDWR)
except OSError: tty = None
print(os.getpid() == os.getpgrp() == os.getsid(0), tty)`;
    const [said] = await output(t, { ...shell(""), command: PYTHON, args: ["-c", script] });
    assert.equal(said, "True None\n");
  });

  test("it gets no file of ours but the one that it has to hold", async (t) => {
    const path = join(folder(t), "x");
    const [other, held] = [openPrivate(path, "append"), openPrivate(path, "append")];
    t.after(() => [other, held].forEach((fd) => fs.closeSync(fd)));
    const script = `
import os
found = []
for fd in range(200):
    try: found.append([fd, os.fstat(fd).st_ino == os.stat(${JSON.stringify(path)}).st_ino])
    except OSError: pass
print(found)`;
    const command = { ...shell(""), command: PYTHON, args: ["-c", script] };
    assert.equal((await output(t, command))[0], "[[0, False], [1, False], [2, False]]\n");
    assert.equal((await output(t, { ...command, holds: held }))[0], "[[0, False], [1, False], [2, False], [3, True]]\n");
  });

  test("into files", async (t) => {
    const place = folder(t);
    const [out, err] = [openPrivate(join(place, "out"), "append"), openPrivate(join(place, "err"), "append")];
    const script = "echo out; echo err >&2; (sleep 0.1; echo late) &";
    const agent = await started(t, shell(script, { output: out, errors: err }));
    fs.closeSync(out);
    fs.closeSync(err);
    assert.equal(await agent.exited, 0);
    assert.equal((await agent.ended).exit, 0);
    // A child that was left behind had a moment for its last line.
    assert.deepEqual(["out", "err"].map((name) => fs.readFileSync(join(place, name), "utf8")), ["out\nlate\n", "err\n"]);
  });

  test("why a command cannot start, in the words of Python", async (t) => {
    const place = folder(t);
    const file = (name: string, text: string, mode: number): string => {
      fs.writeFileSync(join(place, name), text);
      fs.chmodSync(join(place, name), mode);
      return join(place, name);
    };
    const cases: (readonly [string, readonly string[], string])[] = [
      [join(place, "it's missing"), [], place],
      ["no-such-command", [], place],
      [file("no right", "#!/bin/sh\n", 0o644), [], place],
      [place, [], place],
      [file("no interpreter", "#!/nonexistent/x\n", 0o755), [], place],
      ["/bin/echo", ["x".repeat(3_000_000)], place],
      ["/bin/echo", ["a\0b"], place],
      ["/bin/echo", [], join(place, "missing")],
      ["/nonexistent/x", [], join(place, "missing")],
      ["/bin/echo", [], join(place, "no right")],
    ];
    // Without its first line, Linux gives a script to /bin/sh. Python refuses it there too.
    const script = file("no program", "exit 3\n", 0o755);
    if (process.platform === "linux") {
      assert.equal(await (await started(t, { ...shell(""), command: script, args: [] })).exited, 3);
    } else cases.push([script, [], place]);
    if (!root) {
      fs.mkdirSync(join(place, "closed"), { mode: 0o600 });
      cases.push(["/bin/echo", [], join(place, "closed")]);
    }
    const popen = `
import json, subprocess, sys
for command, args, cwd in json.load(open(sys.argv[1])):
    try: print(json.dumps(subprocess.Popen([command] + args, cwd=cwd).wait()))
    except (OSError, ValueError) as exc: print(json.dumps(str(exc)))`;
    fs.writeFileSync(join(place, "cases"), JSON.stringify(cases));
    const said = python(popen, join(place, "cases")).trim().split("\n");
    const words = said.map((line) => JSON.parse(line) as string);
    const agents = new Agents();
    for (const [index, [command, args, cwd]] of cases.entries()) {
      const { agent, reason } = await agents.start({ ...shell(""), command, args, folder: cwd });
      assert.deepEqual([agent, reason], [null, words[index]], command);
    }
  });

  test("Windows is refused", async (t) => {
    const real = process.platform;
    t.after(() => Object.defineProperty(process, "platform", { value: real }));
    Object.defineProperty(process, "platform", { value: "win32" });
    await assert.rejects(new Agents().start(shell("")), { name: "UnsupportedSystemError" });
  });
});

describe("the exit is a number, below 0 for a signal", () => {
  test("of real processes", async (t) => {
    for (const [script, exit] of [
      ["exit 0", 0],
      ["exit 7", 7],
      ["exit 255", 255],
      ["kill -TERM $$", -15],
      ["kill -KILL $$", -9],
    ] as const) {
      const agent = await started(t, shell(script));
      assert.deepEqual([await agent.exited, (await agent.ended).exit], [exit, exit], script);
    }
  });

  test("for every signal that Python and Node both know", () => {
    for (const [name, number] of Object.entries(vectors.signals)) {
      assert.equal(exitNumber(null, name as NodeJS.Signals), number);
    }
    assert.equal(exitNumber(3, null), 3);
  });
});

describe("input", () => {
  test("a long text goes in, and what comes out is whole", async (t) => {
    const text = "派活 😀\n".repeat(300_000);
    const [said, end] = await output(t, shell("cat", { input: { text } }));
    assert.equal(said, text);
    assert.equal(end.exit, 0);
  });

  test("an agent that does not read its text is no error", async (t) => {
    const [said, end] = await output(t, shell("exec 0<&-; echo done", { input: { text: "x".repeat(3_000_000) } }));
    assert.deepEqual([said, end], ["done\n", { exit: 0, fault: null, cutOff: false }]);
  });

  test("an open pipe takes messages, and its end tells the agent", async (t) => {
    const said = lines();
    const script = 'while read -r line; do echo "got $line"; done; echo end';
    const agent = await started(t, shell(script, { input: "open", output: said.read }));
    await agent.write("one\n");
    assert.equal(await said.next(), "got one");
    await Promise.all([agent.write("two\n"), agent.write(Buffer.from("three\n"))]);
    assert.deepEqual([await said.next(), await said.next()], ["got two", "got three"]);
    agent.closeInput();
    assert.equal(await said.next(), "end");
    assert.equal((await agent.ended).exit, 0);
    await assert.rejects(agent.write("late\n"), { name: "InputError", why: "closed" });
  });

  test("an agent that does not read cannot hold up a message for ever", async (t) => {
    const agent = await started(t, shell("exec sleep 30", { input: "open" }));
    const began = performance.now();
    await assert.rejects(agent.write("x".repeat(3_000_000), 300), { name: "InputError", why: "stuck" });
    // The next message would follow half of the last one.
    await assert.rejects(agent.write("x"), { name: "InputError", why: "closed" });
    assert.ok(performance.now() - began < 10_000);
  });

  test("a message to an agent that ends meanwhile", async (t) => {
    const agent = await started(t, shell("sleep 0.2", { input: "open" }));
    await assert.rejects(agent.write("x".repeat(3_000_000)), { name: "InputError", why: "closed" });
    await agent.ended;
  });

  test("without input the agent sees the end at once", async (t) => {
    assert.equal((await output(t, shell("cat; echo end")))[0], "end\n");
  });

  test("all three are sockets: Linux does not open them again by their paths", async (t) => {
    for (const [byPath, open] of [
      ["cat /dev/stdin", "cat <&0"],
      ["cat > /dev/stdout", "cat >&1"],
      ["cat > /dev/stderr", "cat >&2"],
    ] as const) {
      const [said] = await output(t, shell(`${byPath} || echo refused`, { input: { text: "x\n" } }));
      if (process.platform === "linux") assert.match(said, /refused/, byPath);
      else assert.equal(said, "x\n", byPath);
      assert.equal((await output(t, shell(open, { input: { text: "x\n" } })))[0], "x\n", open);
    }
  });

  test("bash does not take a socket for a login from far away", { skip: !fs.existsSync("/bin/bash") }, async (t) => {
    // It would read ~/.bashrc then, and what that prints would come before the first message.
    const home = folder(t);
    fs.writeFileSync(join(home, ".bashrc"), "echo from bashrc\n");
    for (const [given, input, level] of [
      [undefined, "open", "2"],
      ["0", "open", "2"], // As after `exec` in the first shell.
      ["3", "open", "4"],
      [undefined, "none", "1"],
    ] as const) {
      const env = { PATH: process.env["PATH"], HOME: home, SHLVL: given };
      const args = ["-c", "echo $SHLVL"];
      const [said] = await output(t, { ...shell(""), command: "/bin/bash", args, env, input });
      assert.equal(said, `${level}\n`, `SHLVL ${given}, input ${input}`);
    }
  });
});

describe("output", () => {
  test("lines, whatever the pieces are", async () => {
    const seen: string[] = [];
    const read = byLines(10, async (line) => {
      await new Promise((resolve) => setImmediate(resolve));
      seen.push(line.toString());
    });
    const pieces = ["a", "b\n", "\n\nlong", "er\r\nx\ny", "\n", "1234567890", "\nno end"];
    for (const piece of pieces) await read(Buffer.from(piece));
    assert.deepEqual(seen, ["ab", "", "", "longer\r", "x", "y", "1234567890"]);
    const message = "a line is larger than 10 bytes";
    await assert.rejects(async () => read(Buffer.from("12345")), { name: "OutputError", message });
  });

  test("a line that is too long ends the agent", async (t) => {
    const read = byLines(100_000, () => undefined);
    const agent = await started(t, shell("while :; do printf xxxxxxxxxxxxxxxxxxxx; done", { output: read }));
    const { exit, fault } = await agent.ended;
    assert.equal(fault?.message, "a line is larger than 100000 bytes");
    assert.ok(exit !== null && exit !== 0);
  });

  test("many small pieces of one line", async () => {
    let length = 0;
    const read = byLines(5_000_000, (line) => void (length = line.length));
    const began = workedMs();
    for (let n = 0; n < 1_000_000; n += 1) await read(Buffer.from("xy"));
    await read(Buffer.from("\n"));
    assert.equal(length, 2_000_000);
    assert.ok(workedMs() - began < 20_000);
  });

  test("the first bytes are kept, and the agent goes on", async (t) => {
    const kept = keepFirst(1000);
    const agent = await started(t, shell("head -c 3000000 /dev/zero; exit 4", { output: kept.read }));
    assert.equal((await agent.ended).exit, 4);
    assert.deepEqual([kept.kept().bytes.length, kept.kept().cut], [1000, true]);
    const all = keepFirst(3);
    await all.read(Buffer.from("abc"));
    assert.deepEqual([all.kept().bytes.toString(), all.kept().cut], ["abc", false]);
  });

  test("a slow reader slows the agent down", async (t) => {
    const place = folder(t);
    const script = `
import os
for n in range(400):
    os.write(1, b"x" * 100000)
    with open("count", "w") as fh: fh.write(str(n + 1))`;
    let open = (): void => undefined;
    const gate = new Promise<void>((resolve) => (open = resolve));
    let count = 0;
    const read = async (piece: Buffer): Promise<void> => {
      await gate;
      count += piece.length;
    };
    const agent = await started(t, { ...shell(""), command: PYTHON, args: ["-c", script], folder: place, output: read });
    const file = join(place, "count");
    const written = (): number => (fs.existsSync(file) ? Number(fs.readFileSync(file, "utf8")) : 0);
    let before = -1;
    await until("the agent has to wait", async () => {
      const [last, now] = [before, written()];
      before = now;
      await new Promise((resolve) => setTimeout(resolve, 300));
      return now > 0 && last === now;
    });
    assert.ok(written() < 40, `${written()} of 400`);
    open();
    assert.equal((await agent.ended).exit, 0);
    assert.equal(count, 40_000_000); // The end came after all of it.
  });

  test("the end comes once, after a reader that needs longer than the agent", async (t) => {
    const seen: string[] = [];
    const slow: Reader = async (piece) => {
      await new Promise((resolve) => setTimeout(resolve, 1400));
      seen.push(piece.toString());
    };
    const agent = await started(t, shell("echo a; sleep 0.2; echo b", { output: slow }));
    void agent.exited.then(() => seen.push("exited"));
    const end = await agent.ended;
    assert.deepEqual([seen, end], [["exited", "a\n", "b\n"], { exit: 0, fault: null, cutOff: false }]);
    assert.equal(await agent.ended, end);
  });

  test("the end of the output is told, also while the agent goes on", async (t) => {
    const said = lines();
    const closes = await started(t, shell("echo last words; exec 1>&-; exec sleep 30", { output: said.read }));
    let over = false;
    void closes.exited.then(() => (over = true));
    await closes.outputEnded;
    assert.deepEqual([said.all, over], [["last words"], false]); // All of it was read before.
    await closes.end();

    // Whatever happens, it is told at some time: here somebody else holds the output open.
    const held = await started(t, shell("sleep 30 & exit 0"));
    await Promise.all([held.outputEnded, held.ended]);
    // Of a file nobody can tell. There it is the end of the command.
    const fd = openPrivate(join(folder(t), "out"), "append");
    t.after(() => fs.closeSync(fd));
    const file = await started(t, shell("exec 1>&-; sleep 0.3; exit 0", { output: fd }));
    const first = Promise.race([file.exited.then(() => "exit"), file.outputEnded.then(() => "output")]);
    assert.equal(await first, "exit");
    await file.outputEnded;
  });

  test("a reader that fails ends the agent, and the error is told", async (t) => {
    const agent = await started(t, shell("echo x; exec sleep 30", {
      output: () => {
        throw new Error("no space");
      },
    }));
    const { exit, fault } = await agent.ended;
    assert.deepEqual([exit, fault?.message], [-15, "no space"]);
  });

  test("a program that has left the group cannot hold up the end", async (t) => {
    const script = `
import subprocess, sys, time
child = subprocess.Popen(["/bin/sh", "-c", sys.argv[1]], start_new_session=True)
print(child.pid, flush=True)
time.sleep(float(sys.argv[2]))`;
    const again = "n=0; while [ $n -lt 600 ]; do echo again; sleep 0.1; n=$((n+1)); done";
    const atOnce = (): undefined => undefined;
    const slowly = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 1));
    for (const [left, wait, least, stays] of [
      ["exec sleep 20", atOnce, 800, 0],
      [again, atOnce, 800, 0],
      ["exec yes", atOnce, 0, 0],
      ["exec yes", slowly, 0, 0], // The reader is busy whenever somebody looks.
      ["exec sleep 20", atOnce, 800, 20], // Here the command is ended.
    ] as const) {
      const said = lines();
      const read: Reader = async (piece) => {
        if (said.all.length === 0) await said.read(piece);
        await wait();
      };
      const args = ["-c", script, left, String(stays)];
      const agent = await started(t, { ...shell(""), command: PYTHON, args, output: read });
      const child = Number((await said.next()).trim());
      t.after(() => alive(child) && process.kill(child, "SIGKILL")); // It has a session of its own.
      if (stays > 0) await agent.end();
      const exit = await agent.exited;
      const began = performance.now();
      assert.deepEqual(await within(systemClock, 9000, agent.ended), { exit, fault: null, cutOff: true }, left);
      const took = performance.now() - began;
      assert.ok(took >= least && took < 8000, `${left}: ${took} ms`);
    }
  });
});

describe("the end of an agent", () => {
  test("it is asked first, and may finish", async (t) => {
    const said = lines();
    const script = `trap "echo saved; exit 5" TERM; echo ready; ${GOES_ON}`;
    const agent = await started(t, shell(script, { output: said.read }));
    await said.next();
    assert.equal(await agent.end(), "asked");
    assert.deepEqual([await agent.ended, said.all], [{ exit: 5, fault: null, cutOff: false }, ["ready", "saved"]]);
    assert.equal(await agent.end(), "asked"); // Once more changes nothing.
  });

  test("one that can go on later is asked with Ctrl-C before that", async (t) => {
    const traps = 'trap "echo int; exit 6" INT; trap "echo term; exit 7" TERM';
    const script = `${traps}; echo ready; ${GOES_ON}`;
    for (const [interrupt, expected] of [[true, "int"], [false, "term"]] as const) {
      const said = lines();
      const agent = await started(t, shell(script, { output: said.read, interrupt }));
      await said.next();
      assert.equal(await agent.end(), "asked");
      await agent.ended;
      assert.deepEqual(said.all, ["ready", expected]);
    }
  });

  test("what does not listen is forced, with all that it has started", async (t) => {
    const said = lines();
    const deaf = `trap "" TERM INT; ${GOES_ON}`;
    const script = `(${deaf}) & echo $!; sleep 60 & echo $!; ${deaf}`;
    const agent = await started(t, shell(script, { output: said.read, interrupt: true }));
    const pids = [await said.next(), await said.next()].map(Number);
    const began = performance.now();
    assert.equal(await agent.end(), "forced");
    const took = performance.now() - began;
    assert.ok(took >= 4900 && took < 20_000, `${took} ms`); // 3 s after SIGINT, 2 s after SIGTERM.
    assert.equal((await agent.ended).exit, -9);
    await until("nobody is left", () => ![agent.pid, ...pids].some(alive));
  });

  test("a child may save its work after the command is gone, for as long as the end takes", async (t) => {
    // The command is only a wrapper. Without somebody who reads, the last words of the child would end it.
    const script = `
import os, signal, sys, time
if os.fork() == 0:
    def save(*_):
        time.sleep(1.2)
        sys.stderr.write("x" * 6000000) # Otherwise less may come after the command.
        time.sleep(0.1)
        os.write(1, b"saving\\n") # print() fails if the signal has come inside of the one below.
        open(sys.argv[1], "w").close()
        os._exit(0)
    signal.signal(signal.SIGINT, save)
    print("ready", flush=True)
else:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
time.sleep(30)`;
    const said = lines();
    const saved = join(folder(t), "saved");
    const args = ["-c", script, saved];
    const agent = await started(t, { ...shell(""), command: PYTHON, args, output: said.read, interrupt: true });
    await said.next();
    assert.equal(await agent.end(), "asked");
    assert.deepEqual(await agent.ended, { exit: -2, fault: null, cutOff: false });
    assert.deepEqual([said.all, fs.existsSync(saved)], [["ready", "saving"], true]);
  });

  test("the command has ended, but not what it has started", async (t) => {
    const said = lines();
    const agent = await started(t, shell('(trap "" TERM; sleep 60) & echo $!; exit 3', { output: said.read }));
    const child = Number(await said.next());
    const end = await agent.ended;
    assert.deepEqual(end, { exit: 3, fault: null, cutOff: true });
    assert.equal(alive(child), true); // It is left alone until somebody ends it.
    assert.equal(await agent.end(), "forced");
    await until("the child is gone", () => !alive(child));
    assert.equal(await agent.ended, end);
  });

  test("a group that is over never gets a signal again", async (t) => {
    const quick = await started(t, shell("exit 0"));
    const longer = await started(t, shell("sleep 0.6 & exit 0"));
    await Promise.all([quick.ended, longer.exited]);
    await until("the group of the second one is empty", () => {
      try {
        process.kill(-longer.pid, 0);
        return false;
      } catch {
        return true;
      }
    });
    await new Promise((resolve) => setTimeout(resolve, 600)); // Now both numbers may belong to others.
    const kill = t.mock.method(process, "kill", () => true);
    assert.deepEqual([await quick.end(), await longer.end()], ["itself", "itself"]);
    assert.equal(kill.mock.callCount(), 0);
  });

  test("every signal goes to the group of the agent and to nobody else", async (t) => {
    const said = lines();
    const agent = await started(t, shell(`trap "" TERM; echo ready; ${GOES_ON}`, { output: said.read }));
    await said.next();
    const real = process.kill.bind(process);
    const kill = t.mock.method(process, "kill", real);
    assert.equal(await agent.end(), "forced");
    const asked = new Set(kill.mock.calls.map((call) => call.arguments[0]));
    assert.deepEqual([...asked], [-agent.pid]);
    for (const pid of [-1, 0, 1, process.pid, process.ppid]) {
      assert.throws(() => new Agent({} as ChildProcess, pid, shell(""), systemClock), RangeError);
    }
  });

  test("an agent hears Ctrl-C also if paihuo was started to ignore it", async (t) => {
    // nohup and `&` in a script do that, and it is inherited.
    const script = `
      import { Agents } from ${JSON.stringify(join(import.meta.dirname, "../src/os/process.ts"))};
      // Not by way of a shell: that of Debian can lose the signal while it starts a command.
      const command = { command: "sleep", args: ["60"], folder: "/", env: process.env };
      const none = () => undefined;
      const { agent } = await new Agents().start({ ...command, input: "none", output: none, errors: none, interrupt: true });
      console.log(await agent.end(), (await agent.ended).exit);`;
    const command = 'trap "" INT; exec "$0" --input-type=module -e "$1"';
    assert.equal(await helper(t, "/bin/sh", ["-c", command, process.execPath, script]).line(), "asked -2");
  });
});

describe("when the server stops", () => {
  test("all agents end side by side, and no new one starts", async (t) => {
    const agents = new Agents();
    const stubborn = `trap "" TERM; echo ready; ${GOES_ON}`;
    const said = [lines(), lines(), lines(), lines()];
    const all = await Promise.all(said.map((output) => started(t, shell(stubborn, { output: output.read }), agents)));
    await Promise.all(said.map((output) => output.next()));
    const began = performance.now();
    await agents.endAll();
    const took = performance.now() - began;
    assert.ok(took >= 1900 && took < 7000, `${took} ms`); // One after the other would take 8 s.
    assert.deepEqual(await Promise.all(all.map(async (agent) => (await agent.ended).exit)), [-9, -9, -9, -9]);
    assert.deepEqual(await agents.start(shell("exit 0")), { agent: null, reason: "paihuo is stopping" });
    await agents.endAll();
  });

  test("a reader that hangs does not hold it up", async (t) => {
    const agents = new Agents();
    let called = false;
    const hangs = (): Promise<void> => new Promise(() => (called = true));
    const agent = await started(t, shell("echo x; exec sleep 60", { output: hangs }), agents);
    await until("the reader has something", () => called);
    const began = performance.now();
    await agents.endAll();
    const took = performance.now() - began;
    assert.ok(took >= 2900 && took < 15_000, `${took} ms`);
    assert.equal(await agent.exited, -15);
  });

  test("what an ended command has left behind is not touched", async (t) => {
    const agents = new Agents();
    const said = lines();
    const agent = await started(t, shell("sleep 60 >&- 2>&- & echo $!", { output: said.read }), agents);
    const child = Number(await said.next());
    await agent.ended;
    await agents.endAll();
    assert.equal(alive(child), true);
    assert.equal(await agent.end(), "asked");
    await until("the child is gone", () => !alive(child));
  });
});
