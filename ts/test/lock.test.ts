import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { SYSTEM_WAY, isLocked, lockFolder, lockLog } from "../src/os/lock.ts";
import type { LockWay } from "../src/os/lock.ts";
import { PYTHON, folder, helper, python, until } from "./help.ts";

const ROOT = join(import.meta.dirname, "../..");
const source = (name: string): string => JSON.stringify(join(import.meta.dirname, "../src/os", name));

// The real functions of paihuo.py and paihuo_cli.py, in a copy in the folder of the test.
// Its code comes from __pycache__ next to the original: to compile the copy takes longer than all else.
const LOAD = `
import importlib.machinery, importlib.util, os, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
def load(folder):
    spec = importlib.util.spec_from_file_location("paihuo_copy", os.path.join(folder, "paihuo.py"))
    module = importlib.util.module_from_spec(spec)
    original = importlib.machinery.SourceFileLoader("paihuo", ${JSON.stringify(join(ROOT, "paihuo.py"))})
    exec(original.get_code("paihuo"), vars(module))
    return module
mod = load(sys.argv[1])
`;
const PYTHON_LOCKS = `${LOAD}
try:
    lock = mod.lock_folder()
    print("locked", flush=True)
except SystemExit as exc:
    print(exc, flush=True)
sys.stdin.readline()
`;
const PYTHON_ASKS = `${LOAD}
import paihuo_cli
print(paihuo_cli.is_lock_held(sys.argv[1]))
`;
const PYTHON_LOG = `${LOAD}
print(mod.still_runs(sys.argv[2]))
`;

// What flock of util-linux does with "-n 3", for a Mac, which does not have that program.
const STAND_IN = `#!/usr/bin/env python3
import fcntl, sys
kind = fcntl.LOCK_UN if "-u" in sys.argv else fcntl.LOCK_SH if "-s" in sys.argv else fcntl.LOCK_EX
if sys.argv[-1] != "3" or not ("-u" in sys.argv or "-n" in sys.argv):
    sys.exit(64)
try:
    fcntl.flock(3, kind | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)
`;

function place(t: TestContext): string {
  const path = folder(t);
  for (const name of ["paihuo.py", "history_stats.py"] as const) {
    fs.copyFileSync(join(ROOT, name), join(path, name));
  }
  return path;
}

function standIn(t: TestContext): LockWay {
  const path = join(folder(t), "flock");
  fs.writeFileSync(path, STAND_IN.replace("/usr/bin/env python3", python("import sys; print(sys.executable)").trim()));
  fs.chmodSync(path, 0o755);
  return ["/nonexistent/flock", path];
}

/** A server of the new version, as far as the lock goes. */
function server(t: TestContext, path: string, way: LockWay, more = "") {
  const script = `
    import { lockFolder, lockLog } from ${source("lock.ts")};
    import { spawn } from "node:child_process";
    const way = ${JSON.stringify(way)};
    try {
      const lock = await lockFolder(process.argv[1], way);
      ${more}
      console.log("locked");
      process.stdin.resume().on("data", async () => { await lock.release(); console.log("released"); });
    } catch (error) { console.log(error.message); process.exit(1); }`;
  return helper(t, process.execPath, ["--input-type=module", "-e", script, path]);
}

const ways: readonly (readonly [string, (t: TestContext) => LockWay])[] = [
  ["the way of this system", () => SYSTEM_WAY],
  ["the way of Linux, with a stand-in for flock", standIn],
];

for (const [name, chosen] of ways) {
  describe(`the folder, ${name}`, () => {
    test("the new version keeps Python out, until it ends", async (t) => {
      const path = place(t);
      const mine = server(t, path, chosen(t));
      assert.equal(await mine.line(), "locked");
      const running = `another paihuo is already running in ${path}`;
      assert.equal(await helper(t, PYTHON, ["-c", PYTHON_LOCKS, path]).line(), running);
      assert.equal(python(PYTHON_ASKS, path), "True\n"); // So `paihuo status` sees it too.
      assert.equal(await server(t, path, chosen(t)).line(), running);
      await mine.end("SIGKILL");
      assert.equal(python(PYTHON_ASKS, path), "False\n");
      assert.equal(await helper(t, PYTHON, ["-c", PYTHON_LOCKS, path]).line(), "locked");
    });

    test("Python keeps the new version out, until it ends", async (t) => {
      const path = place(t);
      const way = chosen(t);
      const other = helper(t, PYTHON, ["-c", PYTHON_LOCKS, path]);
      assert.equal(await other.line(), "locked");
      await assert.rejects(lockFolder(path, way), { message: `another paihuo is already running in ${path}` });
      assert.equal(await isLocked(join(path, "paihuo.lock"), way), true);
      await other.end("SIGKILL");
      const lock = await lockFolder(path, way);
      assert.equal(python(PYTHON_ASKS, path), "True\n");
      await lock.release();
      await lock.release(); // A second time does nothing, not even to a new file with this number.
      assert.equal(python(PYTHON_ASKS, path), "False\n");
    });

    test("an agent does not keep the lock when paihuo is killed", async (t) => {
      const path = place(t);
      const start = `
        const child = spawn("/bin/sleep", ["30"], { detached: true, stdio: "ignore" });
        console.log(child.pid);`;
      const mine = server(t, path, chosen(t), start);
      const agent = Number(await mine.line());
      t.after(() => process.kill(agent, "SIGKILL"));
      assert.equal(await mine.line(), "locked");
      await mine.end("SIGKILL");
      process.kill(agent, 0); // It still runs.
      assert.equal(await isLocked(join(path, "paihuo.lock"), chosen(t)), false);
      assert.equal(python(PYTHON_ASKS, path), "False\n");
    });
  });

  describe(`a log, ${name}`, () => {
    test("one lock at a time, asked without waiting", async (t) => {
      const path = join(place(t), "cli-1.md");
      const way = chosen(t);
      assert.equal(await isLocked(path, way), false); // There is no such file.
      assert.equal(fs.existsSync(path), false);
      fs.writeFileSync(path, "before\n");
      const lock = await lockLog(path, way);
      assert.ok(lock !== null);
      assert.equal(await lockLog(path, way), null);
      assert.equal(await isLocked(path, way), true);
      assert.equal(python(PYTHON_LOG, join(path, ".."), path), "True\n");
      fs.writeSync(lock.fd, "after\n");
      await lock.release();
      assert.equal(fs.readFileSync(path, "utf8"), "before\nafter\n");
      assert.equal(await isLocked(path, way), false);
      const again = await lockLog(path, way);
      assert.ok(again !== null);
      await again.release();
    });

    test("what a command has left behind", async (t) => {
      const path = join(folder(t), "cli-1.md");
      const way = chosen(t);
      const lock = await lockLog(path, way);
      assert.ok(lock !== null);
      const child = spawn("/bin/sleep", ["30"], { detached: true, stdio: ["ignore", lock.fd, "ignore"] });
      const gone = new Promise((resolve) => child.on("exit", resolve));
      t.after(() => child.kill("SIGKILL"));
      assert.equal(await isLocked(path, way), true);
      await lock.release();
      assert.equal(await isLocked(path, way), false);
      const next = await lockLog(path, way); // As with Python, the next turn may begin.
      assert.ok(next !== null);
      assert.equal(child.exitCode, null); // The program goes on, and can still write.
      child.kill("SIGKILL");
      await gone;
      assert.equal(await isLocked(path, way), true); // Its end takes nothing from the next turn.
      await next.release();
    });

    test("who only looks does not get in the way of a turn", async (t) => {
      const path = join(folder(t), "cli-1.md");
      const way = chosen(t);
      for (let n = 0; n < 10; n += 1) {
        const look = isLocked(n % 2 === 0 ? path : path.replace("cli-1", "./cli-1"), way);
        const lock = await lockLog(path, way);
        assert.ok(lock !== null, `round ${n}`);
        assert.equal(await isLocked(path, way), true);
        assert.equal(await look, false);
        await lock.release();
      }
    });

    test("a command that writes to it keeps it when paihuo is killed", async (t) => {
      const path = place(t);
      const log = join(path, "cli-1.md");
      const start = `
        const log = await lockLog(${JSON.stringify(log)}, way);
        const child = spawn("/bin/sleep", ["30"], { detached: true, stdio: ["ignore", log.fd, "ignore"] });
        console.log(child.pid);`;
      const mine = server(t, path, chosen(t), start);
      const agent = Number(await mine.line());
      let over = false;
      t.after(() => void (over || process.kill(agent, "SIGKILL")));
      assert.equal(await mine.line(), "locked");
      await mine.end("SIGKILL");
      assert.equal(await isLocked(log, chosen(t)), true);
      assert.equal(python(PYTHON_LOG, path, log), "True\n"); // After a switch back, too.
      assert.equal(await isLocked(join(path, "paihuo.lock"), chosen(t)), false);
      process.kill(agent, "SIGKILL");
      over = true;
      await until("the lock goes with the command", async () => !(await isLocked(log, chosen(t))));
    });
  });
}

describe("the file of a lock", () => {
  test("is private, and is never replaced or changed", async (t) => {
    const path = folder(t);
    const file = join(path, "paihuo.lock");
    await (await lockFolder(path)).release();
    assert.equal(fs.statSync(file).mode & 0o777, 0o600);
    fs.writeFileSync(file, "of somebody");
    fs.chmodSync(file, 0o644);
    const { ino } = fs.statSync(file);
    await (await lockFolder(path)).release();
    const now = fs.statSync(file);
    assert.deepEqual([now.ino, now.mode & 0o777, fs.readFileSync(file, "utf8")], [ino, 0o644, "of somebody"]);
  });

  test("is not a link", async (t) => {
    const path = folder(t);
    for (const name of ["paihuo.lock", "cli-1.md"]) fs.symlinkSync(join(path, "elsewhere"), join(path, name));
    await assert.rejects(lockFolder(path), { name: "LockError", message: /paihuo\.lock is a link/ });
    await assert.rejects(lockLog(join(path, "cli-1.md")), { code: "ELOOP" });
    assert.equal(fs.existsSync(join(path, "elsewhere")), false);
  });

  test("a folder that is not there, or a folder in its place", async (t) => {
    const path = folder(t);
    await assert.rejects(lockFolder(join(path, "missing")), { code: "ENOENT" });
    fs.mkdirSync(join(path, "paihuo.lock"));
    await assert.rejects(lockFolder(path), { code: "EISDIR" });
  });
});

describe("without a flock that works, paihuo does not start", () => {
  test("it is missing", async (t) => {
    const path = folder(t);
    await assert.rejects(lockFolder(path, ["/nonexistent/flock", "no-such-flock"]), {
      name: "LockError",
      message: "cannot lock: the program flock is missing (it is part of util-linux)",
    });
  });

  test("it fails or does not know its options", async (t) => {
    const path = folder(t);
    const bad = join(path, "flock");
    fs.writeFileSync(bad, "#!/bin/sh\necho 'bad  option' >&2\nexit 64\n", { mode: 0o755 });
    await assert.rejects(lockFolder(path, [bad]), { name: "LockError", message: "cannot lock: flock: bad option (exit 64)" });
    fs.writeFileSync(bad, "#!/bin/sh\nkill -9 $$\n");
    await assert.rejects(lockFolder(path, [bad]), { name: "LockError", message: "cannot lock: flock: no answer (exit -9)" });
    const count = fs.readdirSync("/dev/fd").length;
    for (let n = 0; n < 5; n += 1) await assert.rejects(lockFolder(path, [bad]));
    assert.ok(fs.readdirSync("/dev/fd").length <= count + 2, "it leaves no file open");
  });
});
