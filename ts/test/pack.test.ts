/** pack/: all that needs no esbuild. The rest is in pack-bundle.test.ts. */

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import { basename, dirname, join } from "node:path";
import { describe, test } from "node:test";

import { checkedEsbuild } from "../pack/esbuild.ts";
import { appFiles, repositoryFiles } from "../pack/files.ts";
import { make } from "../pack/make.ts";
import { PLATFORMS, nodeArchive, pinnedRelease } from "../pack/node-release.ts";
import { tar } from "../pack/tar.ts";
import { translated } from "../pack/trace.ts";
import { folder, python } from "./help.ts";
import { ROOT, freePort } from "./http-help.ts";
import { TS, WITHOUT_XZ, filesIn, onlyBytes, privateIn, sha256, shop } from "./pack-help.ts";

const NPM_DATE = Date.parse("1985-10-26T08:15:00Z") / 1000;

function write(place: string, files: Readonly<Record<string, string>>, mode = 0o644): void {
  for (const [path, text] of Object.entries(files)) {
    fs.mkdirSync(dirname(join(place, path)), { recursive: true });
    fs.writeFileSync(join(place, path), text, { mode });
  }
}

describe("a tar", () => {
  const file = (path: string, text = "", mode: 0o644 | 0o755 = 0o644) => ({ path, data: Buffer.from(text), mode });

  test("is the same in whatever order its files come, and other programs can read it", (t) => {
    const files = [file("x/node", "#!/bin/sh\n", 0o755), file("x/a/b.txt", "b".repeat(512)), file("x/empty"), file("x/B", "c".repeat(1025))];
    const packed = tar(files);
    assert.deepEqual(tar(files.toReversed()), packed);
    const path = join(folder(t), "x.tar");
    fs.writeFileSync(path, packed);
    const script = `
import json, sys, tarfile
with tarfile.open(sys.argv[1]) as packed:
    rows = [[m.name, packed.extractfile(m).read().decode(), m.mode, m.mtime, m.uid, m.gid, m.uname, m.gname] for m in packed]
print(json.dumps(rows))`;
    const sorted = ["x/B", "x/a/b.txt", "x/empty", "x/node"].map((name) => files.find((one) => one.path === name));
    const rows = sorted.map((one) => [one?.path, one?.data.toString(), one?.mode, NPM_DATE, 0, 0, "", ""]);
    assert.deepEqual(JSON.parse(python(script, path)), rows);
  });

  test("refuses a name that it cannot write, and two files of one name", () => {
    for (const path of ["x/派.md", `x/${"y".repeat(99)}`]) assert.throws(() => tar([file(path)]), { name: "Problem" });
    assert.throws(() => tar([file("x/a"), file("x/a")]), /x\/a/);
    assert.doesNotThrow(() => tar([file(`x/${"y".repeat(98)}`)]));
  });
});

describe("Node", () => {
  test("is pinned for each platform: one version 24, and a sum", () => {
    const { version, sums } = pinnedRelease();
    assert.match(version, /^v24\.\d+\.\d+$/);
    for (const platform of PLATFORMS) assert.match(sums.get(`node-${version}-${platform}.tar.xz`) ?? "", /^[0-9a-f]{64}$/);
  });

  test("is fetched once, and never used with a wrong sum", async (t) => {
    const source = await shop(t, ["linux-x64"], onlyBytes);
    const [[name = "", good] = []] = source.goods;
    assert.ok(good !== undefined);
    const path = join(source.cache, name);
    for (let turn = 0; turn < 2; turn += 1) assert.deepEqual(await nodeArchive(source, "linux-x64"), good);
    assert.deepEqual([source.asked, fs.readFileSync(path)], [[`/dist/${source.release.version}/${name}`], good]);
    fs.writeFileSync(path, "half of i");
    assert.deepEqual(await nodeArchive(source, "linux-x64"), good);
    assert.deepEqual([source.asked.length, fs.readFileSync(path)], [2, good]);

    fs.rmSync(path);
    source.goods.set(name, Buffer.from("something else"));
    await assert.rejects(nodeArchive(source, "linux-x64"), /node-v24\.99\.0-linux-x64\.tar\.xz has the SHA-256 [0-9a-f]{64}, not [0-9a-f]{64}/);
    source.goods.clear();
    await assert.rejects(nodeArchive(source, "linux-x64"), /^Problem: cannot fetch http:\/\/127.*: 404/);
    await assert.rejects(nodeArchive({ ...source, mirror: `http://127.0.0.1:${await freePort()}` }, "linux-x64"), /^Problem: cannot fetch http:.*ECONNREFUSED/);
    assert.deepEqual(fs.readdirSync(source.cache), []); // Nothing that somebody could take for a good one.
    await assert.rejects(nodeArchive(source, "darwin-x64"), /no sum for node-v24\.99\.0-darwin-x64\.tar\.xz/);
  });
});

test("esbuild is the pinned one, unless somebody names another one with its version", (t) => {
  const place = folder(t);
  const says = (version: string): string => `#!/bin/sh\necho ${version}\n`;
  write(place, { "package.json": JSON.stringify({ devDependencies: { esbuild: "0.28.2" } }) });
  assert.throws(() => checkedEsbuild(place, {}), /^Problem: esbuild 0\.28\.2 is missing: run `npm install` in .*PAIHUO_ESBUILD/);
  write(place, { "node_modules/esbuild/bin/esbuild": says("0.28.2"), other: says("0.27.7") }, 0o755);
  assert.equal(checkedEsbuild(place, {}), join(place, "node_modules/esbuild/bin/esbuild"));
  const other = { PAIHUO_ESBUILD: join(place, "other") };
  assert.throws(() => checkedEsbuild(place, other), /is esbuild 0\.27\.7, not the pinned 0\.28\.2.*PAIHUO_ESBUILD_VERSION=0\.27\.7/);
  assert.equal(checkedEsbuild(place, { ...other, PAIHUO_ESBUILD_VERSION: "0.27.7" }), other.PAIHUO_ESBUILD);
  assert.throws(() => checkedEsbuild(place, { PAIHUO_ESBUILD: join(place, "none") }), /^Problem: cannot run .*none: .*ENOENT/);
});

describe("what comes from the repository", () => {
  test("is only what git knows, with the modes that git has", (t) => {
    const place = folder(t);
    write(place, { "examples/a.py": "a", "skills/x/run.sh": "x" }, 0o755);
    write(place, { "docs/b.md": "b", LICENSE: "l", "AGENTS.md": "g", "x-targets.example.json": "[]", "docs/c.example.json": "{}" });
    write(place, { "tests/t.py": "t", "paihuo.py": "p" });
    assert.equal(spawnSync("git", ["init", "-q"], { cwd: place }).status, 0);
    // As in a copy without git that lies in the repository of something else: half a package must not be made of it.
    assert.throws(() => repositoryFiles(place), /^Problem: git cannot say what belongs to /);
    assert.equal(spawnSync("git", ["add", "."], { cwd: place }).status, 0);
    // What somebody has tried out in his folder.
    write(place, { "examples/targets.json": "a key", "examples/__pycache__/a.pyc": "x", "x-targets.json": "a key", "y.example.json": "a key" });
    fs.chmodSync(join(place, "docs/b.md"), 0o600);
    const found = repositoryFiles(place).map(({ path, data, mode }) => [path, data.toString(), mode]);
    assert.deepEqual(found, [
      ["AGENTS.md", "g", 0o644], ["LICENSE", "l", 0o644], ["docs/b.md", "b", 0o644], ["docs/c.example.json", "{}", 0o644],
      ["examples/a.py", "a", 0o755], ["skills/x/run.sh", "x", 0o755], ["x-targets.example.json", "[]", 0o644],
    ]);
    fs.symlinkSync("/etc/hosts", join(place, "docs/link.md"));
    assert.equal(spawnSync("git", ["add", "."], { cwd: place }).status, 0);
    assert.throws(() => repositoryFiles(place), /docs\/link\.md is no plain file/);
    assert.throws(() => repositoryFiles(folder(t)), /^Problem: git cannot say what belongs to /);
  });

  test("is what install.sh puts next to the Python version", () => {
    const script = fs.readFileSync(join(ROOT, "install.sh"), "utf8");
    const [, names = ""] = /for f in (README\.md [\w. ]+); do/.exec(script) ?? [];
    const [, folders = ""] = /for d in ([\w ]+); do/.exec(script) ?? [];
    assert.ok(names.includes("LICENSE") && folders.includes("examples") && script.includes('"$src_dir"/*.example.json'));
    const packed = appFiles(ROOT, "").map(({ path }) => path);
    const examples = fs.readdirSync(ROOT).filter((name) => name.endsWith(".example.json"));
    assert.deepEqual([...names.split(" "), ...examples].filter((name) => !packed.includes(name)), []);
    assert.deepEqual(folders.split(" ").filter((name) => !packed.some((path) => path.startsWith(`${name}/`))), []);
  });
});

test("a path is private if it says something about this computer", (t) => {
  assert.deepEqual(privateIn("mkdir /tmp/x; ls ~/.paihuo/app /home/alice", ["/tmp", "/app", "/home/al"]), []);
  assert.deepEqual(privateIn("at file:///home/al/x.ts:1:2, /srv/x", ["/home/al", "/srv/x", "/srv/y"]), ["/home/al", "/srv/x"]);
  const place = folder(t);
  assert.deepEqual(privateIn(`cannot open ${place}/x`, []), [basename(place)]);
});

/** What a package may have, and what only the tests and the sources have. */
const EXPECTED = /^(paihuo\.mjs|node|RUNTIME|README\.md|AGENTS\.md|LICENSE(\.node)?|[\w-]+\.example\.json|(docs|examples|skills)\/.+)$/;
const UNWANTED = /(^|\/)(tests?|node_modules|__pycache__|\.[^/]+)(\/|$)|\.(ts|pyc|log|map)$|api-key|registry\.json/;

describe("the packages", () => {
  const made = { code: "console.log(process.version, process.argv[2]);\n", map: "{}" };

  test("are the same each time, have a sum each, and hold what they should", { skip: WITHOUT_XZ }, async (t) => {
    const [place, node] = [folder(t), await shop(t, PLATFORMS)];
    const outs = ["one", "two"].map((name) => join(place, name));
    for (const out of outs) await make({ root: ROOT, out, made, platforms: PLATFORMS, node });
    const [one = "", two = ""] = outs;
    const archives = PLATFORMS.flatMap((platform) => ["gz", "xz"].map((kind) => `paihuo-${platform}.tar.${kind}`));
    const files = ["RUNTIME", ...archives, "paihuo.mjs", "paihuo.mjs.map"].sort();
    assert.deepEqual(filesIn(one).filter((path) => !path.startsWith("npm/")), ["SHA256SUMS", ...files].sort());
    assert.deepEqual(filesIn(two), filesIn(one));
    for (const path of filesIn(one)) assert.ok(fs.readFileSync(join(one, path)).equals(fs.readFileSync(join(two, path))), path);
    const sums = files.map((name) => `${sha256(fs.readFileSync(join(one, name)))}  ${name}\n`);
    assert.equal(fs.readFileSync(join(one, "SHA256SUMS"), "utf8"), sums.join(""));
    assert.equal(fs.readFileSync(join(one, "RUNTIME"), "utf8"), "v24.99.0\n");
    for (const name of archives) checkArchive(join(one, name), join(place, name));
    // No date, and not the system that has packed it.
    for (const name of archives.filter((path) => path.endsWith(".gz"))) {
      assert.equal(fs.readFileSync(join(one, name)).toString("hex", 0, 10), "1f8b08000000000002ff");
    }
  });

  /** Unpacks one with the program that a user has, and looks at all that is in it. */
  function checkArchive(archive: string, place: string): void {
    fs.mkdirSync(place);
    const done = spawnSync("tar", ["-xf", archive, "-C", place], { encoding: "utf8" });
    assert.deepEqual([done.status, done.stderr], [0, ""]);
    assert.deepEqual(fs.readdirSync(place), ["paihuo"]); // It does not strew its files about.
    const app = join(place, "paihuo");
    const files = filesIn(app);
    assert.deepEqual(files.filter((path) => !EXPECTED.test(path) || UNWANTED.test(path)), []);
    const own = ["node", "LICENSE.node", "RUNTIME", "paihuo.mjs", "LICENSE", "README.md"];
    const others = ["examples/mock_acp.py", "docs/plugins.md", "skills/paihuo/SKILL.md", "cli-targets.example.json"];
    assert.deepEqual([...own, ...others].filter((path) => !files.includes(path)), []);
    for (const path of files.filter((name) => name !== "node")) { // The stand-in for Node has the path of this one.
      assert.deepEqual(privateIn(fs.readFileSync(join(app, path), "utf8")), [], path);
      assert.equal(fs.statSync(join(app, path)).mtimeMs, NPM_DATE * 1000, path);
    }
    const platform = /\/paihuo-([\w-]+)\.tar\.\w+$/.exec(archive)?.[1];
    assert.equal(fs.readFileSync(join(app, "LICENSE.node"), "utf8"), `The licence of Node for ${platform}.\n`);
    const started = spawnSync(join(app, "node"), [join(app, "paihuo.mjs"), "x"], { encoding: "utf8" });
    assert.equal(started.stdout, `${process.version} x\n`, started.stderr);
  }

  test("hold the Node that was checked, whatever happens to the cache in the meantime", { skip: WITHOUT_XZ }, async (t) => {
    const [out, node] = [join(folder(t), "out"), await shop(t, ["linux-x64"])];
    const [name = ""] = node.goods.keys();
    const say = (line: string): void => {
      if (line === "packing linux-x64") fs.writeFileSync(join(node.cache, name), "another one");
    };
    await make({ root: ROOT, out, made, platforms: ["linux-x64"], node: { ...node, say } });
    assert.equal(fs.readFileSync(join(node.cache, name), "utf8"), "another one");
    const done = spawnSync("tar", ["-xOf", join(out, "paihuo-linux-x64.tar.gz"), "paihuo/LICENSE.node"], { encoding: "utf8" });
    assert.equal(done.stdout, "The licence of Node for linux-x64.\n", done.stderr);
  });

  test("stay as they are if a Node for new ones cannot be fetched", async (t) => {
    const [out, node] = [join(folder(t), "out"), await shop(t, ["linux-x64"], onlyBytes)];
    write(out, { "paihuo.mjs": "of the last build" });
    await assert.rejects(make({ root: ROOT, out, made, platforms: ["linux-x64", "darwin-x64"], node }), /no sum for node-v24\.99\.0-darwin-x64/);
    assert.deepEqual(filesIn(out), ["paihuo.mjs"]);
  });

  test("for npm: a program, no script that runs at the installation, and a README that says how far it is", async (t) => {
    const [out, node] = [join(folder(t), "out"), await shop(t, [])];
    fs.mkdirSync(join(out, "npm"), { recursive: true });
    fs.writeFileSync(join(out, "npm/of-an-old-build.txt"), "x");
    const before = process.umask(0o077); // That of a careful user. It must not get into the package.
    t.after(() => process.umask(before));
    await make({ root: ROOT, out, made, platforms: [], node });
    assert.deepEqual(fs.readdirSync(out).sort(), ["npm", "paihuo.mjs", "paihuo.mjs.map"]);
    const place = join(out, "npm");
    const { files, ...fields } = JSON.parse(fs.readFileSync(join(place, "package.json"), "utf8")) as { files: string[] };
    const own = JSON.parse(fs.readFileSync(join(TS, "package.json"), "utf8")) as { version: string; engines: object };
    assert.deepEqual(fields, {
      name: "paihuo", version: own.version, description: "One local server that hands out tasks to the coding agents on your computer",
      license: "MIT", repository: { type: "git", url: "git+https://github.com/Igloo302/paihuo.git", directory: "ts" },
      bin: { paihuo: "paihuo.mjs" }, engines: own.engines,
    });
    // npm takes these three by itself.
    assert.deepEqual(fs.readdirSync(place).sort(), [...files, "LICENSE", "README.md", "package.json"].sort());
    const modes = new Map(appFiles(ROOT, "").map(({ path, mode }) => [path, mode]));
    modes.set("package.json", 0o644).set("paihuo.mjs", 0o755);
    for (const path of filesIn(place)) assert.equal(fs.statSync(join(place, path)).mode & 0o777, modes.get(path), path);
    assert.deepEqual(fs.readFileSync(join(place, "paihuo.mjs")), fs.readFileSync(join(out, "paihuo.mjs")));
    assert.match(fs.readFileSync(join(place, "README.md"), "utf8"), /It is not finished[^]*还没写完/);
  });
});

test("nothing of a folder stays in a trace, whatever its name is", () => {
  const map = JSON.stringify({ version: 3, names: [], sources: ["src/x.ts"], mappings: "AAAA" });
  const files = ["/a/paihuo.mjs", "file:///a/paihuo.mjs", "file:///a/Apps%20(old)%20%E6%B4%BE/paihuo.mjs"];
  const said = files.map((file) => `at x (${file}:1:1)`).join(", ");
  assert.equal(translated(`${said} at y (file:///b/(c)/y.mjs:1:1)`, map), `${"at x (src/x.ts:1:1), ".repeat(3).slice(0, -2)} at y (file:///b/(c)/y.mjs:1:1)`);
});

test("the command line: what it cannot do it refuses, and changes nothing", () => {
  for (const words of [["windows-x64"], ["bundle", "linux-x64"], ["where", "x"], ["--help"]]) {
    const done = spawnSync(process.execPath, [join(TS, "pack/main.ts"), ...words], { encoding: "utf8", env: { NODE_NO_WARNINGS: "1" } });
    assert.deepEqual([done.status, done.stdout], [2, ""], done.stderr);
    assert.match(done.stderr, /^usage: node pack\/main\.ts /);
  }
});
