/** Two servers that get the same tasks, one of them paihuo.py, and stand-ins for all kinds of agents. */

import assert from "node:assert/strict";
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { systemClock, within } from "../src/os/clock.ts";
import { writeSpeakers } from "./acp-help.ts";
import type { Speakers } from "./acp-help.ts";
import { shell, talker } from "./cli-help.ts";
import type { Target } from "./cli-help.ts";
import { PYTHON, folder, until } from "./help.ts";
import { ROOT, served } from "./http-help.ts";
import type { Server } from "./http-help.ts";
import { writeIsland } from "./island-help.ts";

/**
 * It has an end of its own, because a test run may be killed. Some shells forget a SIGINT that comes
 * in the moment in which a sleep is over, and one that comes just before it counts only afterwards.
 * So its steps are longer than the time limits of these tests, and shorter than the time after SIGINT.
 */
const GOES_ON = "n=0; while [ $n -lt 35 ]; do sleep 1.7; n=$((n+1)); done";
const HANGS = `echo up; ${GOES_ON}`;
const memory = (more: object): Target => {
  const args = ["-S", join(ROOT, "tests/stub_cli_memory.py"), "./memory", "--rights", "read", "{session}", "{prompt}"];
  const fields = { extract: "json-field:item.text", error: "json-field:error.message", resume: ["--resume", "{id}"] };
  return { name: "ours", cmd: PYTHON, args, new: ["--new", "{id}"], ...fields, ...more };
};

/** What agents do, and what they should not do. Those for Python start sooner with -S, and need nothing that is installed. */
const TARGETS: readonly Target[] = [
  shell("echo", 'echo "working"; echo "answer to $1"'),
  shell("slow", 'echo "RESULT: early"; sleep 1; echo "RESULT: late"'),
  shell("silent", "exit 0"),
  shell("half", 'printf "RESULT: a\\nhalf a li"'),
  shell("loud", "yes 'one line of many' | head -c 40000000; echo; echo 'RESULT: loud'; echo the end"),
  shell("fail", 'echo "RESULT: good"; echo "no credit left" >&2; exit 4'),
  shell("dies", "echo x; kill -9 $$"),
  shell("terminal", '[ -t 0 ] || echo "no terminal" >&2; read line < /dev/tty && echo "$line"'),
  shell("reads", 'cat; echo "nothing to read"'),
  shell("where", 'pwd; echo "RESULT: $PWD"'),
  // Not all names: Apple's Python adds some of its own.
  shell("names", "env | sed 's/=.*//' | grep -E '^(HOME|LANG|LC_.*|PAIHUO_.*|PATH|PWD|TEST_KEPT)$' | sort | tr '\\n' ' '"),
  shell("leaves", '(sleep 0.3; echo "RESULT: from the child"; sleep 3) & echo "over"'),
  shell("hangs", HANGS),
  shell("quiet", GOES_ON),
  shell("stubborn", `trap '' INT TERM; ${HANGS}`),
  shell("brief", HANGS, { timeout: 1 }),
  shell("field", "echo '{\"usage\": 1}'", { extract: "json-field:out.text" }),
  shell("json", 'printf "%s\\n" "$1"', { extract: "json-field:out.text" }), // The echo of some shells changes a backslash.
  shell("argv", 'echo "$# $*"', { args: ["--fixed", "x{prompt}", "{prompt}"] }),
  // Without the trap it depends on the moment whether a shell ends with a SIGINT.
  talker("talks", `trap 'exit 3' INT; echo $$ > ../pid; echo "$1"; if [ "$3" = hang ]; then ${GOES_ON}; fi; echo "RESULT: $3"`),
  { name: "none", cmd: "/nonexistent/agent", args: [], extract: "last-line" },
  memory({}),
  memory({ name: "theirs", new: undefined, session_id: "json-field:thread_id" }),
  { name: "bad", cmd: "x", args: ["{session}"], extract: "last-line", resume: ["x"] },
];

export const python = (stub: string, ...args: string[]) => ({ cmd: PYTHON, args: ["-S", join(ROOT, `tests/${stub}.py`), ...args], permission: "work" });
const AGENTS = (
  "ok long wide emoji lone first-only slow-second tool-between message-ids same-message update-inside-text quiet-tool refusal " +
  "permission big-permission v2 auth rpc-error wrapped-error result-then-error bad-text-error crash-in-turn exit-on-cancel exit-after " +
  "exit-slowly cwd crash echo silent gives-up hang cancellable crash-with-child"
).split(" ");

/** Agents that speak ACP: those of the Python tests, and one that remembers its conversations. */
const ACP_TARGETS: readonly object[] = [
  ...AGENTS.map((name) => ({ name, ...python("stub_agent", name) })),
  ...["resume", "load", "missing", "missing,load", "none"].map((ways) => ({ name: `ways-${ways.replace(",", "-")}`, ...python("stub_acp_memory", "./memory", ways) })),
  { name: "mock", cmd: PYTHON, args: ["examples/mock_acp.py"], permission: "work" },
  { name: "reads", ...python("stub_agent", "permission"), permission: "readonly" },
  { name: "brief", ...python("stub_agent", "hang"), timeout: 1 },
  // Everything that does not belong into an output, around a good answer.
  { name: "garbage", ...python("stub_plugin", "./heard", "as-garbage") },
  { name: "none", cmd: "/nonexistent/agent", permission: "work" },
  { name: "bad", cmd: "x", permission: "all" },
];

/** Plugins: tests/stub_plugin.py does what the name of its target says, and some do it already at their start. */
const TURNS = ["plain", "garbage", "ask", "where", "mute", "refusal", "files", "limit", "die", "odd", "hang", "env", "leave"];
type Manifest = { readonly name: string; readonly [field: string]: unknown };
export const stubPlugin = (name: string, start = "", more: object = {}): Manifest => {
  const args = ["-S", join(ROOT, "tests/stub_plugin.py"), "./heard.txt", start];
  return { api: 1, name, version: "0.1.0", cmd: PYTHON, args, targets: TURNS, ...more };
};
const PLUGINS: readonly Manifest[] = [
  stubPlugin("stub", "", { accepts: ["folder", "model", "effort"], files: true, env: ["TEST_KEPT", "PAIHUO_FOLDERS"] }),
  stubPlugin("once", "", { multi_turn: false, files: true, accepts: ["model"] }),
  stubPlugin("one", "", { concurrent: 1 }),
  stubPlugin("resumes", "resume", { concurrent: 2, accepts: ["effort"], files: true }),
  stubPlugin("loads", "load", { files: true, accepts: ["folder"] }),
  ...["crash", "v2", "no-session"].map((start) => stubPlugin(`start-${start}`, start, { concurrent: 1, files: true })),
  stubPlugin("reads"), stubPlugin("brief"),
  stubPlugin("nothing", "", { cmd: "./nothing-here" }),
  stubPlugin("wrong", "", { api: 2, targets: [], env: [5] }),
  stubPlugin("twice"),
];
const ENABLED: readonly unknown[] = [
  ...["echo", "stub", "once", "one", "resumes", "loads", "start-crash", "start-v2", "start-no-session", "nothing", "wrong", "twice", "not-there"].map((name) => ({ name, permission: "work" })),
  ...[{ name: "reads", permission: "readonly" }, { name: "brief", permission: "work", timeout: 1 }, { name: "twice", permission: "work" }, { name: "Bad", permission: "all", timeout: 0 }, 5],
];

/** The scripts of the shell, in one folder for both servers. */
function scripts(place: string): object[] {
  mkdirSync(place);
  return TARGETS.map(({ script, args = [], ...others }) => {
    if (script === undefined) return { args, ...others };
    const path = join(place, `${others.name}.sh`);
    writeFileSync(path, script);
    return { cmd: "/bin/sh", args: [path, ...(args as string[])], ...others };
  });
}

/** What no answer, no log and no agent of this machine may have. */
export const TOKEN = "tok-5c1d0f";
const ID = /[0-9a-f]{8}-[0-9a-f-]{27}|run-[0-9a-f]{12}/;

/** The answers and files without what cannot be the same: ids, times, the folder of a server, and what else has another name there. */
class Plain {
  readonly #others: (readonly [string, string])[];
  readonly #names = new Map<string, string>();

  constructor(place: string) {
    this.#others = [[place, "$BASE"]];
  }

  /** From now on `text` is called `name`. */
  call(text: string, name: string): void {
    this.#others.push([text, name]);
  }

  /** The name of a file. That of a session that nobody has been told of is only "unknown". */
  file(name: string): string {
    const [id] = ID.exec(name) ?? [""];
    return this.#names.has(id) ? this.of(name) : name.replace(id, "unknown");
  }

  of(text: string): string {
    const named = this.#others.reduce((all, [one, name]) => all.replaceAll(one, name), text).replace(new RegExp(ID, "g"), (id) => {
      const known = this.#names.get(id) ?? `#${this.#names.size + 1}`;
      this.#names.set(id, known);
      return known;
    });
    return named
      .replace(/"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\\?"/g, "TIME")
      .replace(/(duration_sec\\?": )[0-9.]+/g, "$1SECONDS")
      .replace(/thread-\d+|moved-\d+|"child": \d+/g, "NUMBER");
  }
}

/** All that has been asked of the stand-in for Vibe Island in this place. */
function linesOf(place: string): string[] {
  const path = join(place, "home/.vibe-island/bin/asked");
  return existsSync(path) ? readFileSync(path, "utf8").trimEnd().split("\n") : [];
}

interface Side {
  readonly server: Server;
  readonly place: string;
  readonly plain: Plain;
  /** The sids of the sessions, by the names that the test gives them. */
  readonly sids: Map<string, string>;
}

export class Pair {
  readonly #t: TestContext;
  readonly #places: readonly [string, string];
  readonly project: string;
  readonly #sides: Side[] = [];
  readonly #known: Readonly<Record<string, string>>;
  #hasIsland = false;
  /** The names in `known` that have shown up. */
  readonly seen = new Set<string>();

  /** `known` has the questions that both answer in different ways, and why. */
  constructor(t: TestContext, known: Readonly<Record<string, string>>) {
    const root = folder(t);
    this.#t = t;
    // If the test fails: without a word before its end, a server would leave its agents behind.
    t.after(async () => {
      for (const { server } of this.#sides) server.kill("SIGTERM");
      await within(systemClock, 10_000, Promise.all(this.#sides.map(({ server }) => server.over)));
    });
    this.#known = known;
    this.#places = [join(root, "python"), join(root, "here-1")]; // Equally long: some answers have a limit.
    this.project = join(root, "project");
    const targets = scripts(join(root, "agents"));
    for (const place of [...this.#places, this.project]) mkdirSync(place);
    for (const place of this.#places) {
      mkdirSync(join(place, "memory"));
      writeFileSync(join(place, "cli-targets.json"), JSON.stringify(targets));
      writeFileSync(join(place, "acp-targets.json"), JSON.stringify(ACP_TARGETS));
      cpSync(join(ROOT, "examples"), join(place, "examples"), { recursive: true });
      cpSync(join(ROOT, "examples/plugin-echo"), join(place, "plugins/echo"), { recursive: true });
      for (const manifest of PLUGINS) this.install(manifest, place);
      writeFileSync(join(place, "plugins.json"), JSON.stringify(ENABLED));
    }
  }

  /** Writes the manifest of a plugin, by default for both. */
  install(manifest: Manifest, ...places: readonly string[]): void {
    for (const place of places.length > 0 ? places : this.#places) {
      mkdirSync(join(place, "plugins", manifest.name), { recursive: true });
      writeFileSync(join(place, "plugins", manifest.name, "plugin.json"), JSON.stringify(manifest));
    }
  }

  /**
   * Gives the user of both a stand-in for Vibe Island, a script of the shell. "$here" is its folder,
   * and "$1" the first word that it is asked. In the file `asked` there it writes down all of them.
   * `programs` are the paths of those that run.
   */
  island(script: string, programs = ""): void {
    this.#hasIsland = true;
    for (const place of this.#places) {
      writeIsland(join(place, "home"), 'echo "$*" >> "$here/asked"; . "$here/does"');
      this.#put(place, "does", script);
    }
    this.run(programs);
  }

  /** From now on these programs run. */
  run(programs: string): void {
    for (const place of this.#places) writeFileSync(join(place, "ps"), `#!/bin/sh\nprintf '${programs}'\n`, { mode: 0o755 });
  }

  /** Vibe Island is not there any more. */
  sink(): void {
    for (const place of this.#places) rmSync(join(place, "home/.vibe-island/bin/island"));
  }

  /** Puts a file next to that script in both folders, at once: it may be reading it just now. */
  put(name: string, text: string | object): void {
    for (const place of this.#places) this.#put(place, name, typeof text === "string" ? text : JSON.stringify(text));
  }

  #put(place: string, name: string, text: string): void {
    const path = join(place, "home/.vibe-island/bin", name);
    writeFileSync(`${path}.new`, text);
    renameSync(`${path}.new`, path);
  }

  /** What both have asked Vibe Island, without the questions of those who wait: how many there are of them depends on the time. */
  asked(): string[] {
    const often = /^(sessions|start --list|show \S+ --limit 50)$/;
    const [python, here] = this.#sides.map(({ place, plain }) => linesOf(place).map((line) => plain.of(line)).filter((line) => !often.test(line)));
    assert.deepEqual(here, python);
    return here ?? [];
  }

  /** How often each has asked it what its sessions do. */
  looks(): number[] {
    return this.#sides.map(({ place }) => linesOf(place).filter((line) => line === "sessions").length);
  }

  /** Gives both these agents for acp: targets, and `more` rows, in the place of the usual ones: a script of the shell starts much faster. */
  speak(speakers: Speakers, more: readonly object[] = []): void {
    for (const place of this.#places) writeSpeakers(place, speakers, more);
  }

  /** Writes a config file in both folders, for the first and for the second one. */
  write(name: string, ...rows: readonly [unknown, unknown]): void {
    for (const [n, place] of this.#places.entries()) writeFileSync(join(place, name), JSON.stringify(rows[n]));
  }

  /** The same file for both, such as one with a token. */
  keep(name: string, text: string): void {
    for (const place of this.#places) writeFileSync(join(place, name), text, { mode: 0o600 });
  }

  /** What has another name in each folder is called the same in all that is compared. Both have to run. */
  call(name: string, ...texts: readonly [string, string]): void {
    for (const [n, { plain }] of this.#sides.entries()) plain.call(texts[n] ?? "", name);
  }

  /** The words of one side, as they are compared. */
  plain(n: 0 | 1, text: string): string {
    return this.#sides[n]?.plain.of(text) ?? text;
  }

  /** Starts paihuo.py in the first folder and the new version in the second one, or the other way round. */
  async begin(turned = false): Promise<void> {
    const old = this.#sides.splice(0);
    for (const [n, place] of this.#places.entries()) {
      const env = { PAIHUO_FOLDERS: this.project, TEST_KEPT: "yes", FAR_TOKEN: TOKEN, ...(this.#hasIsland ? { HOME: join(place, "home") } : {}) };
      const server = await served(this.#t, { folder: place, old: (n === 0) !== turned, env, ...(this.#hasIsland ? { ps: join(place, "ps") } : {}) });
      this.#sides.push({ server, place, plain: old[n]?.plain ?? new Plain(place), sids: old[n]?.sids ?? new Map() });
    }
  }

  async end(signal: "SIGTERM" | "SIGKILL" = "SIGTERM"): Promise<void> {
    for (const { server } of this.#sides) server.kill(signal);
    for (const { server } of this.#sides) assert.equal(await server.over, signal === "SIGTERM" ? 0 : signal, server.said());
  }

  /**
   * Asks both the same and compares the answers. Returns the status. In a question, "$name" stands
   * for the sid that an answer with this name had, and "$name-t1" for that of a task in a batch. Over
   * A2A it is the id of the task.
   */
  async ask(method: "GET" | "POST", target: string, body: string | object = "", name = ""): Promise<number> {
    const text = typeof body === "string" ? body : JSON.stringify(body);
    const question = `${method} ${target} ${text}`.trim();
    const isKnown = question in this.#known;
    const answers = await Promise.all(this.#sides.map(async ({ server, sids, plain }) => {
      const put = (words: string): string => words.replace(/\$([a-z][a-z0-9-]*)/g, (all, key: string) => sids.get(key) ?? all);
      const answer = await server.ask(method, put(target), put(text));
      const { sid, sessions = [], result } = JSON.parse(answer.body) as { sid?: string; sessions?: { id?: string; sid: string | null }[]; result?: { id?: string; task?: { id: string } } };
      const id = sid ?? result?.task?.id ?? result?.id;
      if (name !== "" && id !== undefined) sids.set(name, id);
      for (const row of name === "" ? [] : sessions) sids.set(`${name}-${row.id ?? ""}`, row.sid ?? "none");
      return { status: answer.status, body: isKnown ? answer.body : plain.of(answer.body.trimStart()) }; // A slow answer over A2A begins with spaces, the more the slower.
    }));
    const [python, here] = answers;
    if (isKnown) {
      this.seen.add(question);
      assert.notDeepEqual(here, python, question);
    } else assert.deepEqual(here, python, `${question}\n${this.#sides.map(({ server }) => server.said().slice(-500)).join("\n---\n")}`);
    return here?.status ?? 0;
  }

  /** The answers of both, for a question that is asked until something is so. */
  async bodies(method: "GET" | "POST", target: string, body = ""): Promise<string[]> {
    return Promise.all(this.#sides.map(async ({ server }) => (await server.ask(method, target, body)).body));
  }

  /** Where one of them listens, and the file with its key. */
  address(n: 0 | 1): { readonly url: string; readonly keyFile: string } {
    const { server, place } = this.#sides[n] ?? assert.fail("it does not run");
    return { url: `http://127.0.0.1:${server.port}`, keyFile: join(place, "api-key.txt") };
  }

  /** Each version becomes the node of itself and of the other one, under the same names on both sides. */
  asNodes(more: readonly object[] = []): void {
    const rows = (self: 0 | 1, other: 0 | 1): object[] => {
      const nodes = Object.entries({ self, other }).map(([name, n]) => ({ name, url: this.address(n).url, token_file: this.address(n).keyFile }));
      return [...nodes, ...more];
    };
    this.write("nodes.json", rows(0, 1), rows(1, 0));
    this.call("$OTHER", this.#places[1], this.#places[0]);
  }

  /** Waits until no session runs on either side. Not with /wait: there paihuo.py looks only every three seconds. */
  async quiet(): Promise<void> {
    await until("nothing runs any more", async () => {
      await new Promise((resolve) => setTimeout(resolve, 100)); // Each look asks four servers for all that they have.
      return (await this.bodies("GET", "/sessions")).every((body) => !body.includes('\\"processing\\"'));
    }, 60_000);
  }

  /** Starts a task on both; it has to begin. */
  async start(name: string, target: string, text = "hello", more: object = {}): Promise<void> {
    assert.equal(await this.ask("POST", "/start", { target, text, ...more }, name), 200, name);
  }

  /** Waits for the end of a turn on both sides, and compares all that there is to say about it. */
  async over(name: string): Promise<void> {
    // Not a wait: for that, paihuo.py looks only every three seconds.
    await this.until(name, ({ activity }) => activity !== "processing");
    for (const path of ["/wait?sid=$", "/show?limit=3&sid=$", "/show?extract=result&sid=$", "/wait?sids=$"]) await this.ask("GET", `${path}${name}`);
  }

  /** Waits until the entry of a session is on both disks as somebody says. */
  async until(name: string, is: (entry: { readonly [field: string]: unknown }) => boolean): Promise<void> {
    for (const { place, sids } of this.#sides) {
      await until(`${name} is as it should be`, () => {
        const { sessions } = JSON.parse(readFileSync(join(place, "registry.json"), "utf8")) as { sessions: Record<string, object> };
        return is({ ...sessions[sids.get(name) ?? ""] });
      }, 60_000);
    }
  }

  /**
   * Waits until a session is over for good on both sides. paihuo.py has that on the disk a moment
   * before it says so: until then its answers are those of the live session.
   */
  async gone(name: string): Promise<void> {
    await this.until(name, ({ expired }) => expired === true);
    for (const { server, sids } of this.#sides) {
      await until(`${name} is gone`, async () => {
        const { body } = await server.ask("GET", `/wait?sid=${sids.get(name) ?? ""}`);
        return (JSON.parse(body) as { activity: string }).activity !== "waiting_for_input";
      });
    }
  }

  /** Waits until a session has said something on both sides. */
  async said(name: string, count = 1): Promise<void> {
    for (const { place, sids } of this.#sides) {
      const log = join(place, `logs/${sids.get(name) ?? ""}.md`);
      await until(`a line of ${name}`, () => statSync(log, { throwIfNoEntry: false }) !== undefined && readFileSync(log, "utf8").split("\n").length > count);
    }
  }

  /** Ends the last command of cli:talks: no server knows of it any more. */
  async endAgents(): Promise<void> {
    for (const { place } of this.#sides) {
      const pid = Number(readFileSync(join(place, "pid"), "utf8"));
      assert.ok(pid > 1);
      process.kill(-pid, "SIGKILL");
    }
  }

  /** What is on the disk has to be the same too: the entries with all fields in their order, and the logs. */
  async compareFiles(): Promise<void> {
    const [python, here] = this.#sides.map(({ place, plain }) => {
      const registry = plain.of(readFileSync(join(place, "registry.json"), "utf8")).split("\n");
      const all = readdirSync(join(place, "logs"), { recursive: true, encoding: "utf8" });
      const logs = all.filter((file) => statSync(join(place, "logs", file)).isFile()).map((file) => {
        const text = readFileSync(join(place, "logs", file), "latin1");
        return [plain.file(file), plain.of(text.slice(0, 10_000)), text.length, statSync(join(place, "logs", file)).mode & 0o777] as const;
      });
      return { registry, logs: logs.toSorted((one, other) => (one.join() < other.join() ? -1 : 1)) };
    });
    assert.deepEqual(here, python);
  }
}
