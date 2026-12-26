/** A folder that paihuo.py has really worked in, and the questions that both versions are asked. */

import { cpSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { registryText } from "../src/core/registry.ts";
import { isJsonObject, parsePythonJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { coreVectors, logFiles } from "./core-help.ts";
import { PYTHON, folder, until } from "./help.ts";
import { ROOT, served } from "./http-help.ts";

const stub = (name: string): string => join(ROOT, "tests", `stub_${name}.py`);
const acp = (name: string) => ({ name, cmd: PYTHON, args: [stub("agent"), name], permission: "work" });
const cli = (name: string, more: object = {}) => {
  return { name, cmd: PYTHON, args: [stub("cli"), name, "{prompt}"], extract: "last-line", ...more };
};

/** The stand-in agents that make the sessions, and entries that both versions have to skip. */
function writeConfigs(place: string): void {
  const args = [stub("cli_memory"), join(place, "../memory"), "--rights", "read", "{session}", "{prompt}"];
  const conversation = { new: ["--new", "{id}"], resume: ["--resume", "{id}"], extract: "json-field:item.text" };
  const does = { cmd: PYTHON, args: [stub("plugin"), join(place, "../heard.txt")] };
  const plugin = { ...does, targets: ["plain", "files"], files: true };
  const acps = ["ok", "long", "emoji", "refusal", "crash-in-turn", "hang", "echo"].map(acp);
  const clis = [cli("echo"), cli("json", { extract: "json-field:out.0.text" }), cli("long"), cli("fail"), cli("scripted")];
  const itself = { name: "self", url: "http://127.0.0.1:PORT/a2a/acp:ok/", token_file: "api-key.txt" };
  const configs = {
    "acp-targets.json": [...acps, { name: "bad" }, 5, { ...acp("late"), timeout: 0 }],
    "cli-targets.json": [...clis, { name: "ours", cmd: PYTHON, args, ...conversation }, cli("odd", { resume: ["x"] })],
    "a2a-targets.json": [itself, { name: "token", url: "https://x.example", token: "x" }],
    "plugins.json": [{ name: "echo", permission: "work" }],
    "plugins/echo/plugin.json": { api: 1, name: "echo", version: "0.1.0", ...plugin },
  };
  mkdirSync(join(place, "plugins/echo"), { recursive: true });
  for (const [name, rows] of Object.entries(configs)) writeFileSync(join(place, name), JSON.stringify(rows));
}

/**
 * Sessions of every kind that paihuo.py has made itself, some of them cut off by kill -9, and next
 * to them old, broken and hostile ones. Returns the folder; nothing runs in it any more.
 */
export async function livedIn(t: TestContext): Promise<string> {
  const root = folder(t);
  const [place = "", project = ""] = ["paihuo", "project", "memory"].map((name) => join(root, name));
  for (const name of ["paihuo", "project", "memory"]) mkdirSync(join(root, name));
  writeConfigs(place);
  const server = await served(t, { folder: place, old: true, env: { PAIHUO_FOLDERS: project } });
  const config = join(place, "a2a-targets.json");
  writeFileSync(config, readFileSync(config, "utf8").replace("PORT", String(server.port)));
  const begin = async (target: string, text = "hello", more: object = {}): Promise<string> => {
    const { status, body } = await server.ask("POST", "/start", JSON.stringify({ target, text, ...more }));
    const { sid } = JSON.parse(body) as { sid?: string };
    if (status !== 200 || sid === undefined) throw new Error(`${target}: ${body}`);
    return sid;
  };
  // Not /wait: paihuo.py looks only every three seconds.
  const over = async (sid: string): Promise<string> => {
    await until(`the end of ${sid}`, async () => {
      const { stdout } = JSON.parse((await server.ask("GET", "/sessions")).body) as { stdout: string };
      const { sessions } = JSON.parse(stdout) as { sessions: { sid: string; activity: string }[] };
      return sessions.some((row) => row.sid === sid && row.activity !== "processing");
    }, 30_000);
    return sid;
  };
  const hand = ["file://$F/a%20b.png", "file://$F/%E6%B4%BE.txt"];
  const tasks: [string, string?, object?][] = [
    ["acp:ok", "first", { run: "one", report: true }],
    ["acp:long"],
    ["acp:emoji", "\u6d3e\u6d3b \u{1f600}"],
    ["acp:refusal"],
    ["acp:crash-in-turn"],
    ["cli:echo", "RESULT: said", { run: "one" }],
    ["cli:json"],
    ["cli:long"],
    ["cli:fail"],
    ["cli:ours", "echo once", { folder: project }],
    ["a2a:self", "far"],
    ["echo:plain"],
    ["echo:files", JSON.stringify({ make: ["a b.png", "\u6d3e.txt"], hand })],
  ];
  for (const [target, text, more] of tasks) {
    const sid = await over(await begin(target, text, more));
    if (target === "acp:ok" || target === "cli:ours") {
      await server.ask("POST", "/send", JSON.stringify({ sid, text: "again" }));
      await over(sid);
    }
    if (target !== "acp:ok") await server.ask("POST", "/stop", JSON.stringify({ sid }));
    if (target === "cli:json" || target === "acp:refusal") await server.ask("POST", "/archive", JSON.stringify({ sid }));
  }
  await begin("acp:hang", "cut off", { run: "two" });
  const half = await begin("cli:scripted", JSON.stringify({ out: "RESULT: half wri", sleep: 2, code: 0 }), { run: "two" });
  // paihuo.py answers before the log is there.
  const log = join(place, `logs/${half}.md`);
  await until("half a line", () => (statSync(log, { throwIfNoEntry: false })?.size ?? 0) > 0);
  server.kill("SIGKILL");
  await server.over;
  addOdd(place);
  // No node and no plugin has a step yet, so no version may have one here.
  for (const name of ["plugins.json", "nodes.json"]) writeFileSync(join(place, name), "[]");
  return place;
}

function part(all: JsonObject, name: string): JsonObject {
  const found = all.get(name);
  return isJsonObject(found) ? found : new Map();
}

function readRegistry(text: string): JsonObject {
  const all = parsePythonJson(text);
  if (!isJsonObject(all)) throw new Error("no registry");
  return all;
}

/** Entries and logs of the vectors, and what a crash may leave next to registry.json. */
function addOdd(place: string): void {
  const path = join(place, "registry.json");
  const all = [readRegistry(readFileSync(path, "utf8"))];
  for (const { registry, logs } of coreVectors.folders.slice(0, 2)) {
    all.push(readRegistry(registry));
    for (const [name, text] of Object.entries(logFiles(logs))) writeFileSync(join(place, "logs", name), text);
  }
  const [runs, sessions] = ["runs", "sessions"].map((name) => new Map(all.flatMap((one) => [...part(one, name)])));
  writeFileSync(path, registryText({ runs: runs ?? new Map(), sessions: sessions ?? new Map() }));
  writeFileSync(`${path}.tmp`, '{"runs": {}, "sess');
}

/** A copy for one of the two versions. The times of the files stay. */
export function copyOf(t: TestContext, place: string): string {
  const copy = folder(t);
  cpSync(place, copy, { recursive: true, preserveTimestamps: true, verbatimSymlinks: true });
  return copy;
}

/** All that is in registry.json and logs/, without the times at which a version has written. */
export function leftIn(place: string): Record<string, string> {
  const entries = readdirSync(join(place, "logs"), { recursive: true, withFileTypes: true });
  const files = entries.filter((entry) => entry.isFile()).map((entry) => join(entry.parentPath, entry.name));
  const paths = ["registry.json", ...files.map((path) => path.slice(place.length + 1)).sort()];
  const read = (path: string): string => readFileSync(join(place, path), "latin1");
  return Object.fromEntries(paths.map((path) => [path, read(path).replace(/("changed": )"[^"]*"/g, "$1null")]));
}

export function sidsIn(place: string): string[] {
  return namesIn(place, "sessions");
}

export function runsIn(place: string): string[] {
  return namesIn(place, "runs");
}

function namesIn(place: string, name: "runs" | "sessions"): string[] {
  return [...part(readRegistry(readFileSync(join(place, "registry.json"), "utf8")), name).keys()];
}
