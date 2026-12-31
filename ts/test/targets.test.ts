import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";

import { extractOf } from "../src/core/conclusion.ts";
import { Targets, cliWord, commandWord } from "../src/core/targets.ts";
import type { A2aTarget, AcpTarget, CliTarget } from "../src/core/targets.ts";
import { coreVectors, installation } from "./core-help.ts";

const HOME = coreVectors.home;
const root = process.getuid?.() === 0;

/** A target with the names that it has in Python. */
function asPython(target: AcpTarget | CliTarget | A2aTarget): object {
  if ("url" in target) {
    const { name, url, tokenEnv, tokenFile, allowHttp, timeout } = target;
    return { url, token_env: tokenEnv, token_file: tokenFile, allow_http: allowHttp, name, timeout };
  }
  if ("permission" in target) return target;
  const { conversation, ...rest } = target;
  const extract = extractOf(target.extract);
  const more = { extract_kind: extract?.kind, extract_path: extract?.kind === "json-field" ? extract.path : null };
  if (conversation === null) return { ...rest, ...more };
  const { first, later, idPath, errorPath, open } = conversation;
  return { ...rest, ...more, new: first, resume: later, session_path: idPath, error_path: errorPath, open };
}

describe("a config file", () => {
  test("has the targets that Python finds in it, and the same is said of it", async (t) => {
    for (const { kind, text, found, said: expected } of coreVectors.configs) {
      const { folder, say, said } = installation(t, null);
      fs.writeFileSync(join(folder, `${kind}-targets.json`), text);
      const targets = new Targets(folder, HOME, say);
      await targets[kind]();
      const read = (await targets[kind]()).map(asPython);
      assert.deepEqual(read, JSON.parse(found.replaceAll("{folder}", folder)), text);
      assert.equal(said.map((line) => `${line}\n`).join(""), expected, text);
    }
  });

  test("the paths in it", () => {
    const place = { folder: coreVectors.base, home: HOME };
    for (const { word, acp, cli } of coreVectors.words) {
      assert.deepEqual([commandWord(word, place), cliWord(word, place)], [acp, cli], word);
    }
  });

  test("is made if it is missing, and never written over", async (t) => {
    const { folder, say } = installation(t, null);
    fs.writeFileSync(join(folder, "cli-targets.json"), "broken");
    const targets = new Targets(folder, HOME, say);
    assert.deepEqual(await targets.counts(), { acp: 0, cli: 0, a2a: 0 });
    assert.deepEqual(fs.readdirSync(folder).sort(), ["cli-targets.json", "logs"], "anybody can ask for the counts");
    assert.deepEqual(await targets.rows(), []);
    const names = ["a2a-targets.json", "acp-targets.json", "cli-targets.json", "nodes.json"];
    assert.deepEqual(fs.readdirSync(folder).filter((name) => name !== "logs").sort(), names);
    assert.deepEqual(names.map((name) => fs.readFileSync(join(folder, name), "utf8")), ["[]\n", "[]\n", "broken", "[]\n"]);
    assert.equal(fs.statSync(join(folder, "acp-targets.json")).mode & 0o777, 0o600);
  });

  test("one that cannot be read has no targets and harms no other", { skip: root }, async (t) => {
    const { folder, say } = installation(t, null);
    const good = '[{"name": "a", "cmd": "b", "extract": "last-line"}]';
    fs.writeFileSync(join(folder, "cli-targets.json"), good);
    fs.writeFileSync(join(folder, "acp-targets.json"), good, { mode: 0o000 });
    fs.mkdirSync(join(folder, "a2a-targets.json"));
    const targets = new Targets(folder, HOME, say);
    assert.deepEqual(await targets.counts(), { acp: 0, cli: 1, a2a: 0 });
    assert.deepEqual((await targets.rows()).map((row) => row["id"]), ["cli:a"]);
  });

  test("is read again each time", async (t) => {
    const { folder, say } = installation(t, null);
    const targets = new Targets(folder, HOME, say);
    const path = join(folder, "acp-targets.json");
    for (const names of [["a"], ["b", "a", "b"], []]) {
      fs.writeFileSync(path, JSON.stringify(names.map((name) => ({ name, cmd: "x", permission: "work" }))));
      assert.deepEqual((await targets.rows()).map((row) => row["id"]), names.map((name) => `acp:${name}`));
    }
  });

  test("whether a target is there can be asked without making a file", async (t) => {
    const { folder, say } = installation(t, null);
    const targets = new Targets(folder, HOME, say);
    assert.equal(await targets.agent("acp:a"), undefined);
    assert.deepEqual(fs.readdirSync(folder), ["logs"]);
    fs.writeFileSync(join(folder, "cli-targets.json"), '[{"name": "a:b", "cmd": "b", "extract": "last-line"}]');
    const ids = ["cli:a:b", "cli:a", "acp:a:b", "a:b", "cli", "", "a2a:a:b", " cli:a:b"];
    assert.deepEqual(await Promise.all(ids.map(async (id) => (await targets.agent(id))?.name)), ids.map((id) => (id === "cli:a:b" ? "a:b" : undefined)));
  });

  test("a token in it is named once for each target, also if the file is read by two at once", async (t) => {
    const { folder, say, said } = installation(t, null);
    const entry = (name: string) => ({ name, url: "https://x.example", token: "s3cret" });
    fs.writeFileSync(join(folder, "a2a-targets.json"), JSON.stringify([entry("a"), entry("b")]));
    const targets = new Targets(folder, HOME, say);
    await Promise.all([targets.rows(), targets.a2a(), targets.counts()]);
    await targets.a2a();
    assert.deepEqual(said.map((line) => line.split(" is ignored")[0]), ["a2a target 'a'", "a2a target 'b'"]);
    assert.doesNotMatch(said.join(), /s3cret/);
  });
});
