import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as fsp from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { join } from "node:path";
import { describe, test } from "node:test";

import * as files from "../src/os/files.ts";
import { folder, helper, vectors } from "./help.ts";

const MODULE = JSON.stringify(join(import.meta.dirname, "../src/os/files.ts"));
const mode = (path: string): number => fs.statSync(path).mode & 0o777;
const read = (path: string): string => fs.readFileSync(path, "utf8");
const root = process.getuid?.() === 0;

describe("a file is replaced as a whole", () => {
  test("text, mode, and nothing is left next to it", async (t) => {
    const path = join(folder(t), "registry.json");
    await files.replaceFile(path, "one \ud83d");
    assert.deepEqual([read(path), mode(path)], ["one \ufffd", 0o600]);
    fs.chmodSync(path, 0o644);
    await files.replaceFile(path, new Uint8Array([0xff, 0x00]));
    assert.deepEqual([[...fs.readFileSync(path)], mode(path)], [[0xff, 0x00], 0o600]);
    assert.deepEqual(fs.readdirSync(join(path, "..")), ["registry.json"]);
  });

  test("many at once: the last one counts, and nobody sees half of one", async (t) => {
    const path = join(folder(t), "registry.json");
    const texts = Array.from({ length: 30 }, (_, n) => String(n).padStart(3).repeat(50_000));
    const writes = texts.map((text) => files.replaceFile(path, text));
    let done = false;
    const all = Promise.all(writes).then(() => (done = true));
    while (!done) {
      if (fs.existsSync(path)) assert.ok(texts.includes(read(path)));
      await new Promise((resolve) => setImmediate(resolve));
    }
    await all;
    assert.equal(read(path), texts.at(-1));
    assert.deepEqual(fs.readdirSync(join(path, "..")), ["registry.json"]);
  });

  test("what a crash has left there does no harm, not even a link", async (t) => {
    const place = folder(t);
    const path = join(place, "registry.json");
    const other = join(place, "other");
    fs.writeFileSync(other, "keep");
    fs.symlinkSync(other, `${path}.tmp`);
    await files.replaceFile(path, "new");
    assert.deepEqual([read(path), fs.lstatSync(path).isFile(), read(other)], ["new", true, "keep"]);
    // As with Python, a link in its own place is replaced and not followed.
    fs.rmSync(path);
    fs.symlinkSync(other, path);
    await files.replaceFile(path, "newer");
    assert.deepEqual([read(path), fs.lstatSync(path).isFile(), read(other)], ["newer", true, "keep"]);
  });

  test("a full disk leaves the old one, and the next write works again", (t) => {
    const place = folder(t);
    fs.writeFileSync(join(place, "registry.json"), "old");
    const script = `
      import { replaceFile, createPrivate, LimitedLog } from ${MODULE};
      import { describeError } from ${JSON.stringify(join(import.meta.dirname, "../src/os/errors.ts"))};
      const said = [];
      const attempt = async (work) => { try { said.push(await work()); } catch (error) { said.push(describeError(error)); } };
      await attempt(() => replaceFile("registry.json", "x".repeat(200000)));
      await attempt(() => createPrivate("api-key.txt", "x".repeat(200000)));
      const log = new LimitedLog("log.md");
      await attempt(() => log.append("x".repeat(200000)));
      await attempt(() => replaceFile("small.json", "small"));
      console.log(JSON.stringify(said));`;
    // No file may have more than some kilobytes here. For a program that is like a full disk.
    const command = 'ulimit -f 8 && exec "$0" --input-type=module -e "$1"';
    const options = { cwd: place, encoding: "utf8", timeout: 30_000 } as const;
    const done = spawnSync("/bin/sh", ["-c", command, process.execPath, script], options);
    assert.equal(done.status, 0, done.stderr);
    const full = "[Errno 27] File too large";
    assert.deepEqual(JSON.parse(done.stdout), [full, full, full, null]);
    assert.deepEqual(fs.readdirSync(place).sort(), ["log.md", "registry.json", "small.json"]);
    assert.deepEqual([read(join(place, "registry.json")), read(join(place, "small.json"))], ["old", "small"]);
  });

  test("it is on the disk before it takes the place of the old one", async (t) => {
    // Only a power cut would show the difference. So this looks at the order of the calls.
    const place = folder(t);
    const path = join(place, "registry.json");
    fs.writeFileSync(path, "old");
    const some = await fsp.open(path);
    const handles = Object.getPrototypeOf(some) as fsp.FileHandle;
    await some.close();
    const real = handles.sync;
    const seen: unknown[] = [];
    t.mock.method(handles, "sync", async function (this: fsp.FileHandle) {
      seen.push([read(path), read(`${path}.tmp`)]);
      await real.call(this);
      seen.push("synced", read(path));
    });
    await files.replaceFile(path, "new");
    assert.deepEqual([seen, read(path)], [[["old", "new"], "synced", "old"], "new"]);
  });

  test("kill -9 at any moment leaves a whole file", async (t) => {
    const place = folder(t);
    const path = join(place, "registry.json");
    const script = `
      import { replaceFile } from ${MODULE};
      console.log("began");
      for (let n = 0; ; n += 1) await replaceFile(process.argv[1], JSON.stringify({ n, text: "x".repeat(300000) }));`;
    for (const pause of [20, 45, 70, 95, 120]) {
      const writer = helper(t, process.execPath, ["--input-type=module", "-e", script, path]);
      await writer.line();
      await new Promise((resolve) => setTimeout(resolve, pause));
      await writer.end("SIGKILL");
      if (fs.existsSync(path)) assert.equal((JSON.parse(read(path)) as { text: string }).text.length, 300_000);
    }
    await files.replaceFile(path, "after");
    assert.deepEqual(fs.readdirSync(place), ["registry.json"]);
  });

  test("an error reaches the caller, and the next write still works", async (t) => {
    const place = folder(t);
    await assert.rejects(files.replaceFile(join(place, "missing", "x"), "x"), { code: "ENOENT" });
    fs.mkdirSync(join(place, "d"));
    const path = join(place, "d");
    const [first, second] = await Promise.allSettled([files.replaceFile(path, "a"), files.replaceFile(path, "b")]);
    assert.deepEqual([first.status, second.status], ["rejected", "rejected"]);
    assert.deepEqual(fs.readdirSync(place), ["d"]);
    fs.rmdirSync(path);
    await files.replaceFile(path, "c");
    assert.equal(read(path), "c");
  });
});

describe("private files and folders", () => {
  test("a file is created once", async (t) => {
    const place = folder(t);
    const path = join(place, "cli-targets.json");
    assert.equal(await files.createPrivate(path, "[]\n"), true);
    assert.equal(await files.createPrivate(path, "other"), false);
    assert.deepEqual([read(path), mode(path)], ["[]\n", 0o600]);
    fs.symlinkSync(join(place, "nowhere"), join(place, "link"));
    assert.equal(await files.createPrivate(join(place, "link"), "x"), false);
    assert.equal(fs.existsSync(join(place, "nowhere")), false);
    await assert.rejects(files.createPrivate(join(place, "no", "x"), "x"), { code: "ENOENT" });
  });

  test("a new file has its name only when it is whole", async (t) => {
    const place = folder(t);
    const path = join(place, "api-key.txt");
    fs.writeFileSync(`${path}.tmp`, "half", { mode: 0o400 }); // A crash has left it.
    const seen: string[][] = [];
    const some = await fsp.open(`${path}.tmp`);
    const handles = Object.getPrototypeOf(some) as fsp.FileHandle;
    await some.close();
    const real = handles.sync;
    t.mock.method(handles, "sync", function (this: fsp.FileHandle) {
      seen.push(fs.readdirSync(place));
      return real.call(this);
    });
    // Two at once: one of them is first, and the content is that one's.
    const both = await Promise.all([files.createPrivate(path, "one"), files.createPrivate(path, "two")]);
    assert.deepEqual([both, read(path), mode(path)], [[true, false], "one", 0o600]);
    assert.deepEqual([seen, fs.readdirSync(place)], [[["api-key.txt.tmp"]], ["api-key.txt"]]);
  });

  test("a new file on a disk that knows no hard links", async (t) => {
    const place = folder(t);
    const path = join(place, "api-key.txt");
    let meanwhile = (): void => undefined;
    const link = t.mock.method(fs.promises, "link", async () => {
      meanwhile();
      throw Object.assign(new Error("operation not supported"), { code: "ENOTSUP" });
    });
    t.after(() => {
      link.mock.restore();
      syncBuiltinESMExports();
    });
    syncBuiltinESMExports();
    assert.equal(await files.createPrivate(path, "one"), true);
    assert.deepEqual([read(path), mode(path), fs.readdirSync(place)], ["one", 0o600, ["api-key.txt"]]);
    fs.rmSync(path);
    meanwhile = () => fs.writeFileSync(path, "of somebody");
    assert.equal(await files.createPrivate(path, "two"), false);
    assert.deepEqual([read(path), fs.readdirSync(place)], ["of somebody", ["api-key.txt"]]);
    assert.equal(link.mock.callCount(), 2);
  });

  test("an odd umask takes no rights from the owner", (t) => {
    const place = folder(t);
    const script = `
      import { createPrivate, replaceFile } from ${MODULE};
      await createPrivate("api-key.txt", "key");
      await replaceFile("registry.json", "one");
      await replaceFile("registry.json", "two");`;
    for (const mask of ["000", "277", "777"]) {
      const command = `umask ${mask} && exec "$0" --input-type=module -e "$1"`;
      const options = { cwd: place, encoding: "utf8", timeout: 30_000 } as const;
      const done = spawnSync("/bin/sh", ["-c", command, process.execPath, script], options);
      assert.equal(done.status, 0, done.stderr);
      const paths = ["api-key.txt", "registry.json"].map((name) => join(place, name));
      assert.deepEqual(paths.map((path) => [mode(path), read(path)]), [[0o600, "key"], [0o600, "two"]], mask);
      for (const path of paths) fs.rmSync(path);
    }
  });

  test("a key that others can read becomes private and stays the same", async (t) => {
    const path = join(folder(t), "api-key.txt");
    for (const before of [0o644, 0o640, 0o604, 0o600, 0o400]) {
      fs.writeFileSync(path, "key\n");
      fs.chmodSync(path, before);
      await files.makePrivate(path);
      assert.deepEqual([read(path), mode(path)], ["key\n", before === 0o400 ? 0o400 : 0o600]);
      fs.rmSync(path);
    }
    await assert.rejects(files.makePrivate(path), { code: "ENOENT" });
  });

  test("a folder", async (t) => {
    const place = folder(t);
    const logs = join(place, "a", "logs");
    assert.equal(await files.ensurePrivateFolder(logs), true);
    assert.equal(mode(logs), 0o700);
    fs.chmodSync(logs, 0o755);
    assert.equal(await files.ensurePrivateFolder(logs), true);
    assert.equal(mode(logs), 0o700);
    fs.writeFileSync(join(place, "file"), "");
    await assert.rejects(files.ensurePrivateFolder(join(place, "file")), { code: "EEXIST" });
  });

  test("a descriptor for an agent", (t) => {
    const path = join(folder(t), "x.stderr.log");
    for (const [how, expected] of [["append", "a"], ["append", "aa"], ["empty", "a"]] as const) {
      const fd = files.openPrivate(path, how);
      fs.writeSync(fd, "a");
      fs.closeSync(fd);
      assert.deepEqual([read(path), mode(path)], [expected, 0o600]);
    }
  });
});

describe("the log of a turn", () => {
  test("has the limit of paihuo.py", () => assert.equal(files.LOG_MAX, vectors.limits.ACP_TURN_MAX));

  test("is the same as that of paihuo.py", (t) => {
    const path = join(folder(t), "acp-x.md");
    for (const { pieces, most, text } of vectors.logs) {
      const log = new files.LimitedLog(path, most);
      log.begin();
      for (const piece of pieces) log.append(piece);
      log.end();
      assert.equal(read(path), text, JSON.stringify([pieces, most]));
      assert.equal(mode(path), 0o600);
    }
  });

  test("a new turn begins with an empty log and its own limit", (t) => {
    const path = join(folder(t), "acp-x.md");
    const log = new files.LimitedLog(path, 5);
    log.begin();
    log.append("123456\ud83d");
    assert.equal(log.full, true);
    log.begin();
    log.append("12");
    log.append("345");
    assert.equal(log.full, false);
    log.end();
    assert.equal(read(path), "12345");
  });
});

test("nothing is written into a pipe, and it does not keep us waiting", async (t) => {
  // paihuo has only one thread: if it waited for somebody who reads, everything would stand still.
  const place = folder(t);
  execFileSync("mkfifo", [join(place, "log.md")]);
  const script = `
    import { LimitedLog, openPrivate } from ${MODULE};
    const log = new LimitedLog("log.md");
    for (const write of [() => log.begin(), () => log.append("x"), () => openPrivate("log.md", "append")]) {
      try { write(); console.log("written"); } catch (error) { console.log(error.name + ": " + error.message); }
    }`;
  const refused = "NotAFileError: log.md is not a file\n".repeat(3);
  const writes = (): string => {
    const options = { cwd: place, encoding: "utf8", timeout: 10_000, killSignal: "SIGKILL" } as const;
    return spawnSync(process.execPath, ["--input-type=module", "-e", script], options).stdout;
  };
  assert.equal(writes(), refused);
  const reader = fs.openSync(join(place, "log.md"), fs.constants.O_RDONLY | fs.constants.O_NONBLOCK);
  t.after(() => fs.closeSync(reader));
  assert.equal(writes(), refused);
});

describe("a last line", () => {
  test("takes the place of the line ends that are there", async (t) => {
    const path = join(folder(t), "log");
    for (const [before, after] of [
      [null, "end\n"],
      ["", "end\n"],
      ["\n\r\n", "end\n"],
      ["one", "one\nend\n"],
      ["one\r\ntwo\r\n\r\n", "one\r\ntwo\nend\n"],
      [" \n", " \nend\n"],
      [`\u6d3e${"\n".repeat(600_000)}`, "\u6d3e\nend\n"], // More than is read at once.
      ["\n".repeat(600_000), "end\n"],
      [`${"x\n".repeat(400_000)}y`, `${"x\n".repeat(400_000)}y\nend\n`],
    ] as const) {
      fs.rmSync(path, { force: true });
      if (before !== null) fs.writeFileSync(path, before);
      await files.addLastLine(path, "end");
      assert.ok(fs.readFileSync(path, "utf8") === after, JSON.stringify(before?.slice(0, 20)));
    }
    fs.rmSync(path);
    await files.addLastLine(path, "\u6d3e");
    assert.deepEqual([fs.readFileSync(path, "utf8"), fs.statSync(path).mode & 0o777], ["\u6d3e\n", 0o600]);
  });

  test("goes into no pipe and no folder", async (t) => {
    const place = folder(t);
    spawnSync("mkfifo", [join(place, "pipe")]);
    await assert.rejects(files.addLastLine(join(place, "pipe"), "end"), { name: "NotAFileError" });
    await assert.rejects(files.addLastLine(place, "end"), { code: "EISDIR" });
  });
});

describe("reading", () => {
  test("with a limit, and never half a character", async (t) => {
    const path = join(folder(t), "x.md");
    fs.writeFileSync(path, "派活派活"); // 12 bytes
    const start = async (most: number) => {
      const found = await files.readStart(path, most);
      return found && [found.bytes.toString(), found.cut];
    };
    const end = async (most: number, of?: number) => {
      const found = await files.readEnd(path, most, of);
      return found && [found.bytes.toString(), found.cut];
    };
    assert.deepEqual(await start(12), ["派活派活", false]);
    assert.deepEqual(await start(100), ["派活派活", false]);
    assert.deepEqual(await start(11), ["派活派", true]);
    assert.deepEqual(await start(2), ["", true]);
    assert.deepEqual(await start(0), ["", true]);
    assert.deepEqual(await end(12), ["派活派活", false]);
    assert.deepEqual(await end(11), ["活派活", true]);
    assert.deepEqual(await end(3), ["活", true]);
    assert.deepEqual(await end(0), ["", true]);
    // As if the file ended earlier. Whoever says where has to know whether that is within a character.
    assert.deepEqual([await end(100, 6), await end(6, 6), await end(5, 6), await end(3, 9)], [["派活", false], ["派活", false], ["活", true], ["派", true]]);
    assert.deepEqual([await end(100, 7), await end(100, 100), await end(100, 0)], [["派活\ufffd", false], ["派活派活", false], ["", false]]);
  });

  test("a large file does not come into memory as a whole", async (t) => {
    const path = join(folder(t), "x.md");
    fs.writeFileSync(path, "first\n");
    fs.truncateSync(path, 3 * 2 ** 30); // A hole: 3 GB that take no place.
    fs.appendFileSync(path, "\nlast but one\nlast\n");
    const before = process.memoryUsage().rss;
    assert.equal((await files.readStart(path, 1000))?.bytes.toString("latin1", 0, 6), "first\n");
    assert.deepEqual(await files.readLastLines(path, 2), ["last but one", "last"]);
    assert.ok(process.memoryUsage().rss - before < 200e6);
  });

  test("the last lines", async (t) => {
    const path = join(folder(t), "stderr.log");
    fs.writeFileSync(path, "one\r\ntwo\u2028three\n\nfive");
    assert.deepEqual(await files.readLastLines(path, 20), ["one", "two", "three", "", "five"]);
    assert.deepEqual(await files.readLastLines(path, 2), ["", "five"]);
    assert.deepEqual(await files.readLastLines(path, 0), []);
    assert.deepEqual(await files.readLastLines(path, 20, 6), ["", "five"]); // The first may not be whole.
    assert.deepEqual(await files.readLastLines(path, 20, 5), ["five"]);
    assert.deepEqual(await files.readLastLines(path, 20, 4), []);
    fs.writeFileSync(path, "");
    assert.deepEqual(await files.readLastLines(path, 5), []);
    assert.deepEqual(await files.readLastLines(`${path}.missing`, 5), []);
  });

  test("what is no file is not read, and does not keep us waiting", async (t) => {
    const place = folder(t);
    execFileSync("mkfifo", [join(place, "pipe")]);
    for (const path of [place, join(place, "pipe")]) {
      for (const read of [files.readStart, files.readEnd]) {
        await assert.rejects(read(path, 10), { name: "NotAFileError", message: / is not a file$/ });
      }
    }
    assert.equal(await files.readStart(join(place, "missing"), 10), null);
  });

  test("without the right to read", { skip: root }, async (t) => {
    const path = join(folder(t), "x");
    fs.writeFileSync(path, "x", { mode: 0o200 });
    await assert.rejects(files.readStart(path, 10), { code: "EACCES" });
  });
});
