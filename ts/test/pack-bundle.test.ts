/** paihuo.mjs, the whole program in one file: the same as src/main.ts, also from an archive that somebody has unpacked. */

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import { basename, delimiter, dirname, join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { bundle } from "../pack/bundle.ts";
import { findEsbuild } from "../pack/esbuild.ts";
import { make } from "../pack/make.ts";
import { translated } from "../pack/trace.ts";
import { VERSION } from "../src/version.ts";
import { coreVectors, logFiles } from "./core-help.ts";
import { folder } from "./help.ts";
import { ROOT, ask, freePort, run, served } from "./http-help.ts";
import { TS, WITHOUT_ESBUILD, WITHOUT_XZ, madeBundle, privateIn, shop } from "./pack-help.ts";
import { questions } from "./side-requests.ts";

/** One with spaces and one that is not ASCII: both are usual in the home of a user. */
const PLACE = "派活 and two words";
const KEY = "a key of this test";
/** Some programs look at every new port of a computer and ask this, without a key. So such a line says nothing about us. */
const STRANGER = '127.0.0.1 - "GET / HTTP/1.1" 401 -';

describe("the file", { skip: WITHOUT_ESBUILD }, () => {
  test("has the same bytes wherever it is made, and says nothing about that place", (t) => {
    const place = join(folder(t), PLACE);
    for (const name of ["ts/src", "ts/package.json", "ts/tsconfig.json", "LICENSE"]) fs.cpSync(join(ROOT, name), join(place, name), { recursive: true });
    const link = join(folder(t), "link");
    fs.symlinkSync(place, link);
    const { code, map } = madeBundle();
    const ts = join(link, "ts");
    // PWD as a shell has it whose user is in there. What `npm install` has installed is only here.
    const env = { ...process.env, PWD: ts, PAIHUO_ESBUILD: findEsbuild(TS, process.env) ?? "" };
    assert.deepEqual(bundle(ts, env), { code, map });
    assert.deepEqual([...privateIn(code), ...privateIn(map)], []);
    const { sources, sourcesContent } = JSON.parse(map) as { sources: string[]; sourcesContent?: unknown };
    assert.deepEqual(sources.filter((path) => !fs.existsSync(join(TS, path)) || !path.startsWith("src/")), []);
    assert.equal(sourcesContent, undefined);
  });

  test("begins with what it is and its licence, can be read, and needs nothing but Node", () => {
    const { code } = madeBundle();
    const licence = fs.readFileSync(join(ROOT, "LICENSE"), "utf8").trimEnd().split("\n");
    const head = code.split("\n").slice(0, licence.length + 6).join("\n");
    assert.ok(head.startsWith(`#!/usr/bin/env node\n/*!\n * paihuo ${VERSION}\n`), head);
    for (const line of licence) assert.ok(head.includes(` * ${line}`.trimEnd()), line);
    const from = [...code.matchAll(/^(?:import|\} from) .*?"([^"]+)";$/gm)].map(([, name = ""]) => name);
    assert.ok(from.length > 50);
    assert.deepEqual(from.filter((name) => !name.startsWith("node:")), []);
    assert.doesNotMatch(code, /\brequire\(|\bimport\(/);
    assert.match(code, /^\/\/ src\/core\/store\.ts$/m);
    assert.ok(Math.max(...code.split("\n").map((line) => line.length)) < 2000);
  });
});

/** An archive with it, unpacked in a folder with an unusual name: the command that starts it. */
async function unpacked(t: TestContext): Promise<readonly string[]> {
  const [place, node] = [folder(t), await shop(t, ["linux-x64"])];
  await make({ root: ROOT, out: join(place, "out"), made: madeBundle(), platforms: ["linux-x64"], node });
  const app = join(place, PLACE);
  fs.mkdirSync(app);
  assert.equal(spawnSync("tar", ["-xf", join(place, "out/paihuo-linux-x64.tar.xz"), "-C", app]).status, 0);
  return [join(app, "paihuo/node"), join(app, "paihuo/paihuo.mjs")];
}

/** A folder of paihuo with some sessions, always the same one. */
function lived(t: TestContext): { readonly place: string; readonly sids: string[] } {
  const place = join(folder(t), PLACE);
  const [vector] = coreVectors.folders;
  assert.ok(vector !== undefined);
  fs.mkdirSync(join(place, "logs"), { recursive: true });
  fs.writeFileSync(join(place, "api-key.txt"), KEY, { mode: 0o600 });
  fs.writeFileSync(join(place, "registry.json"), vector.registry);
  for (const [name, text] of Object.entries(logFiles(vector.logs))) fs.writeFileSync(join(place, "logs", name), text);
  const { sessions } = JSON.parse(vector.registry) as { sessions: object };
  return { place, sids: Object.keys(sessions) };
}

describe("unpacked, with the Node of its archive", { skip: WITHOUT_ESBUILD || WITHOUT_XZ }, () => {
  test("it starts, answers and ends like src/main.ts", async (t) => {
    const [command, packed, plain] = [await unpacked(t), lived(t), lived(t)];
    const servers = await Promise.all([served(t, { folder: packed.place, command }), served(t, { folder: plain.place })]);
    const [here, there] = servers;
    // All of them would take too long, and side.test.ts asks them. These say whether something got lost on the way.
    const some = questions(KEY, packed.sids, []).filter(({ slow = false }, n) => !slow && n % 5 === 0);
    assert.ok(some.length > 100, `${some.length}`);
    let silent = 0; // To an empty line, neither says anything.
    for (const { name, bytes, half = false } of some) {
      const answers = await Promise.all([here, there].map(({ port }) => ask(port, bytes, { half })));
      const [ours, theirs] = answers.map(({ all }) => all.replace(/^Date: .*$/m, "Date: X"));
      if (!/^HTTP\/1\.1 \d/.test(ours ?? "")) silent += 1;
      assert.equal(ours, theirs, name);
    }
    assert.ok(silent < 5, `${silent} of ${some.length}`);
    const health = JSON.parse((await here.ask("GET", "/health")).body) as { version: string };
    assert.equal(health.version, VERSION);
    await there.ask("GET", "/health");
    await ask(here.port, "GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"); // As a stranger.
    for (const server of servers) server.kill("SIGTERM");
    assert.deepEqual(await Promise.all(servers.map(({ over }) => over)), [0, 0]);
    assert.ok(here.said().includes(STRANGER));
    const lines = servers.map((server) => server.said().replace(String(server.port), "PORT").split("\n"));
    const [ours, theirs] = lines.map((all) => all.filter((line) => line !== STRANGER).sort());
    assert.deepEqual(ours, theirs);
  });

  test("it checks a plugin and says its version like src/main.ts, and says its own name in the usage", async (t) => {
    const command = await unpacked(t);
    const place = folder(t);
    const words = ["--check-plugin", join(dirname(command[1] ?? ""), "examples/plugin-echo"), "--prompt", "派活"];
    const [ours, theirs] = [run(t, { folder: place, command, args: words }), run(t, { folder: place, args: words })];
    assert.deepEqual([await ours.over, await theirs.over], [0, 0], ours.said());
    const plain = (said: string): string => said.replace(/paihuo-check-\w+/g, "X").replace(/after \d+\.\d s/g, "after N s");
    assert.equal(plain(ours.said()), plain(theirs.said()));
    assert.match(ours.said(), /RESULT: words sent back: 1\n[^]*\n\nReady to use\. /);
    const [version, theirVersion] = [run(t, { folder: place, command, args: ["--version"] }), run(t, { folder: place, args: ["--version"] })];
    assert.deepEqual([await version.over, await theirVersion.over], [0, 0], version.said());
    assert.equal(version.said(), theirVersion.said());
    const wrong = run(t, { folder: place, command, args: ["--help"] });
    assert.equal(await wrong.over, 2);
    assert.match(wrong.said(), /^usage: node paihuo\.mjs \[folder\], or node paihuo\.mjs --check-plugin <folder> /);
    assert.deepEqual(fs.readdirSync(place), []);
  });
});

describe("the file alone", { skip: WITHOUT_ESBUILD }, () => {
  test("the trace of a mistake of ours leads to the line in src/", async (t) => {
    const place = join(folder(t), PLACE);
    fs.mkdirSync(place);
    const path = join(place, "paihuo.mjs");
    fs.writeFileSync(path, madeBundle().code);
    // Something that nobody has expected happens as soon as paihuo wants to hear a signal.
    const slip = 'process.on=()=>{throw%20new%20Error(%22on%20purpose%22)}';
    const env = { NODE_OPTIONS: `--import=data:text/javascript,${slip}`, PAIHUO_PORT: String(await freePort()) };
    const program = run(t, { folder: place, command: [process.execPath, path], env });
    assert.equal(await program.over, 1);
    assert.match(program.said(), /^paihuo cannot start: Error: on purpose\n[^]* start\d* \(file:.*paihuo\.mjs:\d+:\d+\)\n/);
    const source = fs.readFileSync(join(TS, "src/main.ts"), "utf8").split("\n");
    const line = source.findIndex((text) => text.includes("process.on(signal")) + 1;
    const column = (source[line - 1] ?? "").indexOf("process.on(signal") + "process.".length + 1;
    const lines = translated(program.said(), madeBundle().map).split("\n");
    assert.ok(lines.some((text) => new RegExp(`at .*start\\d* \\(src/main\\.ts:${line}:${column}\\)$`).test(text)), lines.join("\n"));
    assert.equal(translated("paihuo.mjs:1:1 and paihuo.mjs:99999999:1, x.mjs:9:9", madeBundle().map), "paihuo.mjs:1:1 and paihuo.mjs:99999999:1, x.mjs:9:9");
  });

  test("npx starts it by a link in another folder", async (t) => {
    const place = folder(t);
    for (const name of [".bin", "paihuo"]) fs.mkdirSync(join(place, name));
    fs.writeFileSync(join(place, "paihuo/paihuo.mjs"), madeBundle().code, { mode: 0o755 });
    fs.symlinkSync("../paihuo/paihuo.mjs", join(place, ".bin/paihuo"));
    fs.symlinkSync(process.execPath, join(place, ".bin/node"));
    const env = { PATH: `${join(place, ".bin")}${delimiter}${process.env["PATH"] ?? ""}` };
    const program = run(t, { folder: place, command: [join(place, ".bin/paihuo")], args: ["-x"], env });
    assert.equal(await program.over, 2);
    assert.ok(program.said().startsWith(`usage: node ${basename("paihuo/paihuo.mjs")} `), program.said());
  });
});
