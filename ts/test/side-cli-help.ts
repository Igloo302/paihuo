/** Two servers that get the same tasks, one of them paihuo.py, and stand-ins for all kinds of agents. */

import assert from "node:assert/strict";
import { mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { systemClock, within } from "../src/os/clock.ts";
import { shell, talker } from "./cli-help.ts";
import type { Target } from "./cli-help.ts";
import { PYTHON, folder, until } from "./help.ts";
import { ROOT, served } from "./http-help.ts";
import type { Server } from "./http-help.ts";

/** It has an end of its own, because a test run may be killed. */
const GOES_ON = "n=0; while [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done";
const HANGS = `echo up; ${GOES_ON}`;
const memory = (more: object): Target => {
  const args = [join(ROOT, "tests/stub_cli_memory.py"), "./memory", "--rights", "read", "{session}", "{prompt}"];
  const fields = { extract: "json-field:item.text", error: "json-field:error.message", resume: ["--resume", "{id}"] };
  return { name: "ours", cmd: PYTHON, args, new: ["--new", "{id}"], ...fields, ...more };
};

/** What agents do, and what they should not do. */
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
  shell("stubborn", `trap '' INT TERM; ${HANGS}`),
  shell("brief", HANGS, { timeout: 1 }),
  shell("field", "echo '{\"usage\": 1}'", { extract: "json-field:out.text" }),
  shell("json", 'printf "%s\\n" "$1"', { extract: "json-field:out.text" }), // The echo of some shells changes a backslash.
  shell("argv", 'echo "$# $*"', { args: ["--fixed", "x{prompt}", "{prompt}"] }),
  talker("talks", `echo $$ > ../pid; echo "$1"; if [ "$3" = hang ]; then ${GOES_ON}; fi; echo "RESULT: $3"`),
  { name: "none", cmd: "/nonexistent/agent", args: [], extract: "last-line" },
  memory({}),
  memory({ name: "theirs", new: undefined, session_id: "json-field:thread_id" }),
  { name: "bad", cmd: "x", args: ["{session}"], extract: "last-line", resume: ["x"] },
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

/** The answers and files without what cannot be the same: ids, times, the folder of a server. */
class Plain {
  readonly #place: string;
  readonly #names = new Map<string, string>();

  constructor(place: string) {
    this.#place = place;
  }

  of(text: string): string {
    const named = text.replaceAll(this.#place, "$BASE").replace(/[0-9a-f]{8}-[0-9a-f-]{27}|run-[0-9a-f]{12}/g, (id) => {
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
    }
  }

  /** Starts paihuo.py in the first folder and the new version in the second one, or the other way round. */
  async begin(turned = false): Promise<void> {
    const old = this.#sides.splice(0);
    for (const [n, place] of this.#places.entries()) {
      const env = { PAIHUO_FOLDERS: this.project, TEST_KEPT: "yes" };
      const server = await served(this.#t, { folder: place, old: (n === 0) !== turned, env });
      this.#sides.push({ server, place, plain: old[n]?.plain ?? new Plain(place), sids: old[n]?.sids ?? new Map() });
    }
  }

  async end(signal: "SIGTERM" | "SIGKILL" = "SIGTERM"): Promise<void> {
    for (const { server } of this.#sides) server.kill(signal);
    for (const { server } of this.#sides) assert.equal(await server.over, signal === "SIGTERM" ? 0 : signal, server.said());
  }

  /** Asks both the same and compares the answers. "$name" stands for the sid of a session. Returns the status. */
  async ask(method: "GET" | "POST", target: string, body: string | object = "", name = ""): Promise<number> {
    const text = typeof body === "string" ? body : JSON.stringify(body);
    const question = `${method} ${target} ${text}`.trim();
    const isKnown = question in this.#known;
    const answers = await Promise.all(this.#sides.map(async ({ server, sids, plain }) => {
      const put = (words: string): string => words.replace(/\$([a-z][a-z0-9-]*)/g, (all, key: string) => sids.get(key) ?? all);
      const answer = await server.ask(method, put(target), put(text));
      const sid = (JSON.parse(answer.body) as { sid?: string }).sid;
      if (name !== "" && sid !== undefined) sids.set(name, sid);
      return { status: answer.status, body: isKnown ? answer.body : plain.of(answer.body) };
    }));
    const [python, here] = answers;
    if (isKnown) {
      this.seen.add(question);
      assert.notDeepEqual(here, python, question);
    } else assert.deepEqual(here, python, `${question}\n${this.#sides.map(({ server }) => server.said().slice(-500)).join("\n---\n")}`);
    return here?.status ?? 0;
  }

  /** Starts a task on both; it has to begin. */
  async start(name: string, target: string, text = "hello", more: object = {}): Promise<void> {
    assert.equal(await this.ask("POST", "/start", { target, text, ...more }, name), 200, name);
  }

  /** Waits for the end of a turn on both sides, and compares all that there is to say about it. */
  async over(name: string): Promise<void> {
    for (const { server, sids } of this.#sides) {
      const path = `/wait?timeout=1&sid=${sids.get(name) ?? ""}`;
      // Not one long wait: paihuo.py looks only every three seconds.
      await until(`the end of ${name}`, async () => !(await server.ask("GET", path)).body.includes('"processing"'), 60_000);
    }
    for (const path of ["/wait?sid=$", "/show?limit=3&sid=$", "/show?extract=result&sid=$", "/wait?sids=$"]) await this.ask("GET", `${path}${name}`);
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
      const logs = readdirSync(join(place, "logs")).map((file) => {
        const text = readFileSync(join(place, "logs", file), "latin1");
        return [plain.of(file), statSync(join(place, "logs", file)).mode & 0o777, text.length, plain.of(text.slice(0, 10_000))] as const;
      });
      return { registry, logs: logs.toSorted(([one], [other]) => (one < other ? -1 : 1)) };
    });
    assert.deepEqual(here, python);
  }
}
