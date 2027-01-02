/** Which plugins there are, why not the others, and what they may see and hand back. Their sessions are in plugin-sessions.test.ts. */

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import { dirname, join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { pluginVariables } from "../src/core/agent-variables.ts";
import { FILES_MAX, HandedFiles, handedFile } from "../src/core/handed-files.ts";
import { FIELDS, OPTIONS, RESERVED, readManifest } from "../src/core/manifest.ts";
import { Plugins, isUsable, pluginFrom, rowsOfPlugins, statesOf } from "../src/core/plugins.ts";
import type { Plugin } from "../src/core/plugins.ts";
import { Targets } from "../src/core/targets.ts";
import { isJsonObject, parsePythonJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { coreVectors, installation } from "./core-help.ts";
import { enable, pluginVectors, told, writePlugin } from "./plugin-help.ts";

const HOME = coreVectors.home;
const root = process.getuid?.() === 0;

/** With the names that the fields have in Python. */
function asPython({ isOnce, acceptsOnSend, approval: _approval, ...others }: Plugin): object {
  return { ...others, plugin: others.name, multi_turn: !isOnce, accepts_on_send: acceptsOnSend };
}

function plugins(t: TestContext) {
  const place = installation(t, null);
  return { ...place, plugins: new Plugins(place.folder, HOME, place.say), path: join(place.folder, "plugins/echo/plugin.json") };
}

describe("a manifest", () => {
  test("has the problems that Python finds in it, and else what a session needs of it", async (t) => {
    const { folder, path } = plugins(t);
    fs.mkdirSync(dirname(path), { recursive: true });
    for (const { text, problems, elsewhere, config } of pluginVectors.manifests) {
      fs.writeFileSync(path, text);
      const found = await readManifest(dirname(path), "plugins/echo", "echo");
      assert.deepEqual(found.problems.map((words) => told(words).toWellFormed()), problems.map((words) => words.toWellFormed()), text);
      assert.equal((await readManifest(dirname(path), dirname(path), null)).problems.length, elsewhere, text);
      assert.equal(found.manifest === null, config === null, text);
      if (found.manifest === null || config === null) continue;
      const plugin = pluginFrom(found.manifest, { folder: dirname(path), home: HOME }, "work", 7);
      // Nobody needs the last digits of a limit that large.
      assert.deepEqual(asPython(plugin), JSON.parse(config.replaceAll("{folder}", folder)), text);
    }
    assert.deepEqual([FIELDS, OPTIONS, RESERVED], ["PLUGIN_FIELDS", "PLUGIN_OPTIONS", "PLUGIN_RESERVED"].map((name) => pluginVectors.words[name as "PLUGIN_FIELDS"]));
  });

  test("that cannot be read says why, and nobody waits for it", { skip: root }, async (t) => {
    const { folder, plugins: all, path } = plugins(t);
    enable(folder, "echo");
    const reason = async (): Promise<string> => {
      const [found] = await all.all();
      return found !== undefined && "problem" in found ? found.problem : "none";
    };
    assert.equal(await reason(), "there is no plugins/echo/plugin.json");
    fs.mkdirSync(join(folder, "plugins"));
    fs.writeFileSync(join(folder, "plugins/echo"), "a file");
    assert.equal(await reason(), "there is no plugins/echo/plugin.json");
    fs.rmSync(join(folder, "plugins/echo"));
    fs.mkdirSync(dirname(path));
    assert.equal(await reason(), "there is no plugins/echo/plugin.json");
    fs.mkdirSync(path);
    assert.equal(await reason(), "plugin.json is not a file");
    fs.rmdirSync(path);
    assert.equal(spawnSync("mkfifo", [path]).status, 0);
    assert.equal(await reason(), "plugin.json is not a file");
    fs.rmSync(path);
    fs.symlinkSync("nowhere", path);
    assert.equal(await reason(), "plugin.json cannot be read: No such file or directory");
    fs.rmSync(path);
    fs.writeFileSync(path, "{}", { mode: 0 });
    assert.equal(await reason(), "plugin.json cannot be read: Permission denied");
    fs.chmodSync(path, 0o600);
    fs.writeFileSync(path, Buffer.from('{"name": "\xff"}', "latin1"));
    assert.equal(await reason(), "plugin.json is not valid JSON: it is not UTF-8");
    fs.writeFileSync(path, '{\n "api": 1,}');
    assert.equal(await reason(), "plugin.json is not valid JSON: expected a name in double quotes: line 2 column 11");
    fs.truncateSync(path, 60_000_000);
    assert.equal(await reason(), "plugin.json is larger than 50 MB");
  });
});

describe("plugins.json", () => {
  test("says which plugins there are, and what is wrong with it is told once", async (t) => {
    const { folder } = plugins(t);
    for (const [name, manifest] of Object.entries(pluginVectors.installed)) {
      fs.mkdirSync(join(folder, "plugins", name), { recursive: true });
      fs.writeFileSync(join(folder, "plugins", name, "plugin.json"), JSON.stringify(manifest));
    }
    for (const { text, states, limits, ids, said: expected } of pluginVectors.lists) {
      const said: string[] = [];
      const one = new Plugins(folder, HOME, (line) => said.push(line));
      fs.writeFileSync(join(folder, "plugins.json"), text);
      await one.all();
      const found = await one.all();
      assert.deepEqual([...statesOf(found)], states, text);
      assert.deepEqual(found.filter(isUsable).map(({ permission, timeout }) => [permission, timeout]), limits, text);
      assert.deepEqual(rowsOfPlugins(found).map((row) => row["id"]), ids, text);
      assert.deepEqual(said.map(told), expected, text);
    }
  });

  test("is told again only after it was right in between", async (t) => {
    const { folder, plugins: all, said } = plugins(t);
    for (const [text, count] of [["{", 1], ["{", 1], ["[]", 1], ["{", 2], ["5", 3], ["{", 4]] as const) {
      fs.writeFileSync(join(folder, "plugins.json"), text);
      await Promise.all([all.all(), all.all()]);
      assert.equal(said.length, count, text);
    }
  });

  test("is made only when paihuo starts or somebody with a key asks", async (t) => {
    const { folder, plugins: all, said } = plugins(t);
    const path = join(folder, "plugins.json");
    assert.deepEqual([await all.all(), await all.count(), fs.existsSync(path), said], [[], 0, false, []]);
    assert.deepEqual([await all.prepare(), fs.readFileSync(path, "utf8"), fs.statSync(path).mode & 0o777], [[], "[]\n", 0o600]);
    writePlugin(folder, "echo");
    writePlugin(folder, "more", { targets: ["x"] });
    enable(folder, "echo", "gone", "more");
    assert.deepEqual([(await all.prepare()).length, await all.count()], [3, 3]);
    assert.equal((await all.find("more"))?.name, "more");
    assert.equal(await all.find("Echo"), undefined);
  });

  test("a row looks like that of any other target", async (t) => {
    const { folder, plugins: all } = plugins(t);
    writePlugin(folder, "echo", { targets: ["one"] });
    enable(folder, "echo");
    const row = { id: "echo:one", label: "one", agent: "echo", agentKey: "echo", folder: null, tier: "standard" };
    assert.deepEqual(rowsOfPlugins(await all.all()), [row]);
  });
});

test("a plugin gets a short list of variables and what it has asked for, but no token of others", async (t) => {
  const { folder, say } = installation(t, null);
  fs.writeFileSync(join(folder, "a2a-targets.json"), '[{"name": "x", "url": "http://127.0.0.1:1/", "token_env": "HERMES_KEY"}]');
  fs.writeFileSync(join(folder, "nodes.json"), '[{"name": "x", "url": "http://127.0.0.1:1/", "token_env": "BOX_KEY"}]');
  const { all, given } = pluginVectors.variables;
  const environment = Object.fromEntries(all.map((name) => [name, `of ${name}`]));
  for (const [declared, names] of given) {
    const found = await pluginVariables({ targets: new Targets(folder, HOME, say), environment }, declared);
    assert.deepEqual(found, Object.fromEntries(names.map((name) => [name, `of ${name}`])));
  }
});

describe("a file that a plugin hands back", () => {
  function content(text: string): JsonObject {
    const found = parsePythonJson(text);
    assert.ok(isJsonObject(found));
    return found;
  }
  const link = (uri: string): JsonObject => new Map([["type", "resource_link"], ["uri", uri]]);

  test("counts only if it is in the folder of its session, whatever its address says", async (t) => {
    const { folder } = installation(t, null);
    const here = join(folder, "logs/files/acp-1");
    const { made, links, rows } = pluginVectors.files;
    for (const name of made) {
      fs.mkdirSync(dirname(`${here}/${name}`), { recursive: true });
      fs.writeFileSync(`${here}/${name}`, "");
    }
    for (const [name, to] of Object.entries(links)) fs.symlinkSync(to, `${here}/${name}`);
    assert.equal(spawnSync("mkfifo", [join(here, "fifo")]).status, 0);
    for (const { content: text, path } of rows) {
      const found = await handedFile(content(text.replaceAll("$F", here)), here);
      assert.equal(found, path && path.replaceAll("$F", here), text.slice(0, 200));
    }
    // The folder itself may have become a link since.
    fs.renameSync(here, `${here}-moved`);
    fs.symlinkSync(`${here}-moved`, here);
    assert.equal(await handedFile(link(`file://${here}/sub/c.txt`), here), null);
    assert.equal(await handedFile(link(`file://${here}/none`), `${here}-none`), null);
    // Or a file.
    fs.unlinkSync(here);
    fs.writeFileSync(here, "");
    assert.equal(await handedFile(link(`file://${here}`), here), null);
  });

  test("has one path, however it is written, also if logs/files/ is a link", async (t) => {
    const { folder } = installation(t, null);
    fs.mkdirSync(join(folder, "elsewhere/acp-1"), { recursive: true });
    fs.symlinkSync(join(folder, "elsewhere"), join(folder, "logs/files"));
    const [here, real] = [join(folder, "logs/files/acp-1"), join(folder, "elsewhere/acp-1/a.png")];
    fs.writeFileSync(real, "");
    const { dev, ino } = fs.statSync(here);
    const ways = [`${here}/a.png`, real, `/.vol/${dev}/${ino}/a.png`, `/System/Volumes/Data${here}/a.png`, `${folder}/ELSEWHERE/acp-1/a.png`];
    const there = ways.filter((path) => fs.existsSync(path));
    for (const path of there) assert.equal(await handedFile(link(`file://${path}`), here), real, path);
    // By its own number: nobody can tell in which folder it is.
    const number = `/.vol/${dev}/${fs.statSync(real).ino}`;
    if (fs.existsSync(number)) assert.equal(await handedFile(link(`file://${number}`), here), null);
  });

  test("is listed once, of twenty at most, and as long as all paths have room in an answer", async (t) => {
    const { folder } = installation(t, null);
    const here = join(folder, "logs/files/acp-1");
    fs.mkdirSync(here, { recursive: true });
    let refused = 0;
    const list = (): HandedFiles => new HandedFiles(here, () => (refused += 1));
    const hand = async (files: HandedFiles, names: readonly string[]): Promise<number> => {
      refused = 0;
      for (const name of names) {
        fs.writeFileSync(join(here, name), "");
        await files.take(link(`file://${here}/${encodeURIComponent(name)}`));
      }
      return refused;
    };
    const [few, many] = [list(), Array.from({ length: 25 }, (_, n) => `${n}.png`)];
    assert.deepEqual([await hand(few, ["1.png", "2.png", "1.png"]), few.paths], [0, [join(here, "1.png"), join(here, "2.png")]]);
    const all = list();
    assert.deepEqual([await hand(all, many), all.paths], [5, many.slice(0, FILES_MAX).map((name) => join(here, name))]);
    assert.equal(FILES_MAX, pluginVectors.limits.FILES_MAX);
    // In JSON the last two take twice as much room. A shorter one may still fit after a long one.
    for (const sign of ["n", '"', "\\"]) {
      const files = list();
      const names = Array.from({ length: 20 }, (_, n) => `${String(n).padStart(2, "0")}${sign.repeat(248)}`);
      const count = await hand(files, names);
      const size = (paths: readonly string[]): number => JSON.stringify(paths).length + paths.length - 1; // Python writes ", ".
      const most = pluginVectors.limits.FILES_CHARS_MAX;
      assert.deepEqual([files.paths.length, size(files.paths) <= most], [20 - count, true], sign);
      assert.ok(size([...files.paths, join(here, names.at(-1) ?? "")]) > most, sign);
      const room = most - size(files.paths) - 4 - join(here, "").length - 1;
      if (room > 0) assert.equal(await hand(files, ["x".repeat(room)]), 0, sign);
    }
  });

  test("a link that nobody may read leads nowhere", async (t) => {
    const { folder } = installation(t, null);
    const here = join(folder, "logs/files/acp-1");
    fs.mkdirSync(here, { recursive: true });
    fs.symlinkSync(folder, join(here, "sub"));
    fs.writeFileSync(join(folder, "x"), "");
    try {
      fs.lchmodSync(join(here, "sub"), 0);
    } catch {
      return t.skip("links have no rights of their own here");
    }
    assert.equal(await handedFile(link(`file://${here}/sub/x`), here), null);
  });
});
