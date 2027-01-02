/** --check-plugin: what it tells the author of a plugin. Most of it is compared with what paihuo.py says of the same plugin. */

import assert from "node:assert/strict";
import * as fs from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { isCheck, readLine } from "../src/check-arguments.ts";
import { CheckReport } from "../src/core/check-report.ts";
import { checkPlugin } from "../src/core/plugin-check.ts";
import { HandClock } from "../src/os/clock.ts";
import { agentEnvironment } from "../src/settings.ts";
import { passing } from "./acp-help.ts";
import { PYTHON, folder, until } from "./help.ts";
import { ROOT, run, variables } from "./http-help.ts";
import type { Program } from "./http-help.ts";
import { pluginVectors, writePlugin } from "./plugin-help.ts";

const EXAMPLES = join(ROOT, "examples");
const STUB = join(ROOT, "tests/stub_plugin.py");
const SECRET = "fake-secret-1234";

test("the command line is read as Python reads it", () => {
  for (const { words, asked, shown, refusal } of pluginVectors.lines) {
    const found = readLine(words);
    if (asked !== undefined) {
      const [folder, target, prompt] = asked;
      assert.deepEqual(found, { asked: { folder, target, prompt } }, words.join(" "));
    } else assert.deepEqual(found, shown === undefined ? { refusal } : { shown }, words.join(" "));
  }
  for (const words of [[], ["x"], ["--check-plugins", "x"], ["--help"], ["check-plugin", "x"]]) assert.equal(isCheck(words), false);
  for (const words of [["--check-plugin"], ["--check-plugin=x"], ["--target", "x", "--check-plugin", "y"]]) assert.equal(isCheck(words), true);
});

describe("the report", () => {
  test("has a mark and the lines of a finding, and counts what has to be fixed", () => {
    for (const { mark, text, said, failures } of pluginVectors.said) {
      const printed: string[] = [];
      const report = new CheckReport((line) => printed.push(line));
      report.say(mark, text);
      assert.deepEqual([`${printed.join("\n")}\n`, report.failures], [said.toWellFormed(), failures], text);
    }
  });

  test("shows no value of a variable, in whatever way it is written", () => {
    for (const { values, texts } of pluginVectors.secrets) {
      const report = new CheckReport(() => undefined);
      report.hide([...values, undefined]);
      for (const [text, shown] of texts) assert.equal(report.withoutSecrets(text), shown, text);
    }
  });
});

/** Without what cannot be the same: times, and the name of the temporary folder. */
function plain(said: string): string {
  return said.replace(/paihuo-check-[A-Za-z0-9_]+/g, "paihuo-check-X").replace(/after \d+\.\d s/g, "after N s");
}

type Env = Readonly<Record<string, string>>;

interface Check {
  /** A folder with paihuo.py in it, in which both run. */
  readonly place: string;
  /** Runs both with these words, and compares the exit codes and all that they say. */
  both(words: readonly string[], env?: Env): Promise<string>;
  /** The same without main.ts and check.ts around this version: most of a short check is the start of Node. */
  inside(words: readonly string[], env?: Env): Promise<string>;
  /** The same for a new plugin that is tests/stub_plugin.py: `start` and the target say what it does. */
  stub(start: string, target: string, prompt?: string | null, fields?: object): Promise<string>;
  begin(words: readonly string[], env?: Env): Program;
}

function checks(t: TestContext): Check {
  const place = folder(t);
  let count = 0;
  const begin = (words: readonly string[], env: Env = {}, old = false): Program => {
    return run(t, { folder: place, args: words, old, env: { PYTHONDONTWRITEBYTECODE: "1", ...env } });
  };
  const ended = async (program: Program): Promise<Result> => {
    const [code, complaints] = [await program.over, program.complained()];
    // Nobody can tell in which order the lines of two pipes have come.
    const lines = complaints.split("\n").filter(Boolean);
    return { code, complaints, said: plain(lines.reduce((said, line) => said.replace(`${line}\n`, ""), program.said())) };
  };
  const compared = async (words: readonly string[], env: Env | undefined, work: Promise<Result>): Promise<string> => {
    const [old, here] = await Promise.all([ended(begin(words, env, true)), work]);
    assert.deepEqual(here, old, words.join(" "));
    assert.equal(here.code, /^FAIL /m.test(here.said) || here.complaints.startsWith("usage") ? 1 : 0);
    return here.said;
  };
  const both: Check["both"] = (words, env) => compared(words, env, ended(begin(words, env)));
  const inside: Check["inside"] = (words, env) => {
    const all = { TMPDIR: tmpdir(), ...env }; // Their names are in what is said about files.
    return compared(words, all, checkedHere(place, words, all));
  };
  const stub = async (start: string, target: string, prompt: string | null = "hi", fields: object = {}): Promise<string> => {
    const name = `echo${(count += 1)}`;
    const path = writePlugin(place, name, { cmd: PYTHON, args: [STUB, "./heard.txt", start], targets: [target], ...fields });
    // It exists already, or it would be a note that it does not.
    fs.writeFileSync(join(path, "heard.txt"), "");
    return inside(["--check-plugin", path, ...(prompt === null ? [] : ["--prompt", prompt])], { ECHO_TOKEN: SECRET });
  };
  return { place, both, inside, stub, begin };
}

interface Result {
  readonly code: number | string | null;
  readonly complaints: string;
  readonly said: string;
}

/** What check() of check.ts does for main.ts, but in this process. */
async function checkedHere(place: string, words: readonly string[], env: Env = {}): Promise<Result> {
  const line = readLine(words);
  assert.ok("asked" in line, words.join(" "));
  const all = variables({ PYTHONDONTWRITEBYTECODE: "1", ...env });
  let [said, complaints] = ["", ""];
  const print = (lines: string): void => void (said += `${lines}\n`);
  const say = (one: string): void => void (complaints += `${one}\n`);
  const parts = { folder: place, home: all["HOME"] ?? "", environment: agentEnvironment(all), print, say, ending: new AbortController().signal };
  const isFine = await checkPlugin(parts, line.asked);
  return { code: isFine ? 0 : 1, complaints, said: plain(said) };
}

describe("a check says the same as paihuo.py", { concurrency: 4 }, () => {
  test("of the examples", async (t) => {
    const { both, place } = checks(t);
    const echo = join(EXAMPLES, "plugin-echo");
    assert.match(await both(["--check-plugin", echo]), /^ok {4}plugin\.json: echo 0\.1\.0, targets: plain, loud\n {6}Sends back/);
    const said = await both([`--check-plugin=${echo}`, "--target", "loud", "--prompt", "派活 there \u{1f600}"]);
    assert.match(said, /echo, turn 1: 派活 THERE \u{1f600} \n {6}RESULT: words sent back: 3\n/u);
    assert.match(said, /ok {4}the process ended when it was told to stop\n\nReady to use\. /);
    await both(["--check-plugin", join(EXAMPLES, "webhook"), "--prompt", "x"]);
    // It leaves nothing in the folder of paihuo.
    assert.deepEqual(fs.readdirSync(place).sort(), ["history_stats.py", "paihuo.py"]);
  });

  test("of a wrong command line", async (t) => {
    const { both } = checks(t);
    await both(["--check-plugin"]);
    await both(["--check-plugin", "x", "--promt", "y"]);
    await both(["--check-plugin", "nothing-here", "--target", "x"]);
  });

  test("of a manifest", async (t) => {
    const { both, inside, place } = checks(t);
    const mine = { ECHO_TOKEN: SECRET, BOX_KEY: `${SECRET}-box`, PAIHUO_PORT: "1" };
    const write = (path: string, manifest: object | string): string => {
      fs.mkdirSync(join(place, path), { recursive: true });
      fs.writeFileSync(join(place, path, "plugin.json"), typeof manifest === "string" ? manifest : JSON.stringify(manifest));
      return join(place, path);
    };
    // It reads the first message. Python has other words if there is nobody to read it.
    const good = { api: 1, name: "echo", version: "1", cmd: "/bin/sh", args: ["-c", "read x"], targets: ["one"] };
    fs.writeFileSync(join(place, "nodes.json"), '[{"name": "box", "token_env": "BOX_KEY"}]');
    // What is said of these depends on the folder, the home and the variables that check.ts hands on. inside() does not try that.
    const whole: readonly string[] = ["plugins/other", "plugins/echo", "names"];
    for (const [path, manifest, ...more] of [
      ["plugins/other", good], ["my-repo", good], ["plugins/echo", { ...good, args: [...good.args, "--config=./x.json", "-u", "@a/b", " ./派.sh ", "~/none"] }],
      ["all", { api: 2, version: 5, targets: [], env: ["A B", "NOT_SET", 5, "BOX_KEY"], homepage: "x", "\u{1f600}": 1, "\uff5e": 2, Icon: "y" }],
      ["empty", "{}"], ["list", "[]"], ["names", { ...good, env: ["ECHO_TOKEN", "NOT_SET", "BOX_KEY", "PAIHUO_PORT", "BOX_KEY", "HOME"], about: `The key is ${SECRET}.` }],
      ["target", good, "--target", "two"], ["target", good, "--target", ""], ["target", good, "--target", SECRET],
    ] as const) {
      await (whole.includes(path) ? both : inside)(["--check-plugin", write(path, manifest), ...more], mine);
    }
    await both(["--check-plugin", "plugins/../my-repo/"], mine);
  });

  test("of a plugin that does not get ready", async (t) => {
    const { stub } = checks(t);
    assert.match(await stub("crash", "plain"), /\(exit code 3\)\nnote {2}it wrote to stderr.*:\n {6}the app is not installed\n/);
    for (const start of ["v2", "no-session"]) await stub(start, "plain", start === "v2" ? null : "hi");
    await stub("", "plain", null, { cmd: "./nothing-here" });
    await stub("", "plain", null, { cmd: "/bin/sh", args: ["-c", 'read x; echo \'{"id": 1, "error": {"code": -32000, "message": "sign in"}}\'; read x'] });
  });

  test("of a turn", async (t) => {
    const { stub } = checks(t);
    for (const target of ["plain", "garbage", "ask", "mute", "refusal", "limit", "die", "odd"]) await stub("", target);
    assert.match(await stub("stubborn", "mute", null), /FAIL {2}it went on after SIGTERM, so that paihuo had to kill it\n/);
    assert.match(await stub("", "leave", "hi", { cmd: "/bin/sh", args: ["run.sh"], script: 'open; say "RESULT: x"; over' }), /multi_turn has to be false/);
    await stub("", "plain", "hi", { multi_turn: false });
    await stub("load", "plain");
    const deep = `inner=$(head -c 600 /dev/zero | tr '\\0' '['); open; send "{\\"x\\": $inner$(echo "$inner" | tr '[' ']')}"; say "RESULT: x"; over; hear`;
    assert.doesNotMatch(await stub("", "deep", "hi", { cmd: "/bin/sh", args: ["run.sh"], script: deep }), /no messages/);
  });

  test("of files that are handed back", async (t) => {
    const { stub } = checks(t);
    const orders = JSON.stringify({ make: ["a b.png"], hand: ["file://$F/a%20b.png", "file://$F/none.png", null] });
    assert.match(await stub("", "files", orders, { files: true }), /^ok {4}file: file:\/\/.*\/logs\/files\/acp-check\/a%20b\.png$/m);
    await stub("", "files", JSON.stringify({ hand: [`file://${ROOT}/README.md`] }));
  });

  test("and shows no value of a variable", async (t) => {
    const { stub } = checks(t);
    for (const target of ["tell", "die"]) {
      const said = await stub("tell", target, "hi", { env: ["ECHO_TOKEN"] });
      assert.ok(said.includes("my key is [token]") && !said.includes(SECRET), said);
    }
    // Of its errors only the end is shown, and here it begins in the middle of the value.
    const args = ["-c", 'read x; printf "%s%01992d" "$ECHO_TOKEN" 7 >&2'];
    const cut = await stub("", "plain", null, { cmd: "/bin/sh", args, env: ["ECHO_TOKEN"] });
    assert.ok(cut.includes("n]000") && !cut.includes(SECRET.slice(-4)), cut);
  });
});

describe("a check that is ended early", { concurrency: 4 }, () => {
  /** Ignores SIGTERM. Its session id is its pid. */
  const SLOW = `trap '' TERM; hello; hear; result "{\\"sessionId\\": \\"$$\\"}"; n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done`;
  for (const [signals, prompt] of [
    [["SIGTERM"], "x"], [["SIGINT"], "x"], [["SIGHUP", "SIGHUP", "SIGTERM"], "x"], [["SIGHUP"], null], // This one waits for the end of the plugin.
  ] as const) {
    test(`by ${signals.join(" and ")} ${prompt === null ? "at its end" : "in a turn"} ends the plugin first`, async (t) => {
      const { place, begin } = checks(t);
      const temporary = join(place, "tmp");
      fs.mkdirSync(temporary);
      const words = ["--check-plugin", writePlugin(place, "slow", { script: SLOW }), ...(prompt === null ? [] : ["--prompt", prompt])];
      const program = begin(words, { TMPDIR: temporary });
      await until("it has begun", () => /"sessionId": "\d+"/.test(program.said()), 60_000);
      const pid = Number(/"sessionId": "(\d+)"/.exec(program.said())?.[1]);
      for (const signal of signals) {
        program.kill(signal);
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      assert.equal(await program.over, 1);
      assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
      const failures = program.said().split("\n").filter((line) => line.startsWith("FAIL"));
      assert.deepEqual(failures, [prompt === null ? "FAIL  it went on after SIGTERM, so that paihuo had to kill it" : "FAIL  the check was ended before it was done"]);
      assert.match(program.said(), /\n\nNot ready: 1 to fix, see FAIL above\.\n$/);
      assert.deepEqual(fs.readdirSync(temporary), []);
    });
  }

  test("before the plugin has started, starts none", async (t) => {
    const place = folder(t);
    const lines: string[] = [];
    const path = writePlugin(place, "slow", { script: "echo up > \"${0%/*}/up\"; nap" });
    const parts = { folder: place, environment: process.env, print: (line: string) => void lines.push(line), say: assert.fail, ending: AbortSignal.abort() };
    assert.equal(await checkPlugin(parts, { folder: path, target: null, prompt: "x" }), false);
    assert.deepEqual([lines.at(1), fs.existsSync(join(path, "up"))], ["FAIL  the check was ended before it was done", false]);
  });
});

describe("a plugin that", () => {
  /** With a clock that the test moves: `before` says when it begins to go by, and how fast it is then. */
  async function checked(
    t: TestContext,
    plugin: { readonly script: string; readonly multi_turn?: boolean },
    prompt: string | null,
    speed: number,
    before: (lines: readonly string[], temporary: string, clock: HandClock) => Promise<void> = async () => undefined,
  ): Promise<{ readonly isFine: boolean; readonly lines: readonly string[] }> {
    const [place, temporary, clock, lines] = [folder(t), folder(t), new HandClock(), [] as string[]];
    const path = writePlugin(place, "slow", { targets: ["one"], ...plugin });
    const parts = { folder: place, environment: process.env, clock, print: (line: string) => void lines.push(line), say: assert.fail, ending: new AbortController().signal };
    const usual = process.env["TMPDIR"];
    process.env["TMPDIR"] = temporary;
    const check = checkPlugin(parts, { folder: path, target: null, prompt });
    await before(lines, temporary, clock);
    const isFine = await passing(clock, check, speed);
    if (usual === undefined) delete process.env["TMPDIR"];
    else process.env["TMPDIR"] = usual;
    assert.deepEqual(fs.readdirSync(temporary), []);
    return { isFine, lines: lines.slice(1) };
  }

  test("does not answer is told how to", async (t) => {
    const flushed = "; an answer is one line of JSON, and it has to be flushed";
    const never = await checked(t, { script: "nap" }, null, 100);
    assert.deepEqual([never.isFine, never.lines[0]], [false, `FAIL  it did not get ready: initialize timed out${flushed}`]);
    const once = await checked(t, { script: "hello; nap" }, null, 100, (lines) => until("it has said hello", () => lines.length > 1));
    assert.deepEqual([once.isFine, once.lines[1]], [false, `FAIL  it did not get ready: session/new timed out${flushed}`]);
  });

  test("says nothing for two minutes in its turn has failed, as it would for a user", async (t) => {
    const script = 'open; say "on it"; mine=$id; hear; echo "$line" >&2; id=$mine; over cancelled; nap';
    const { isFine, lines } = await checked(t, { script }, "x", 1, async (_lines, temporary, clock) => {
      const log = (): string => join(temporary, fs.readdirSync(temporary)[0] ?? "", "logs/acp-check.md");
      await until("it is on it", () => fs.existsSync(log()) && fs.readFileSync(log(), "utf8") === "on it");
      await clock.advance(120_000);
    });
    assert.equal(isFine, false);
    assert.deepEqual(lines.slice(2, 4), ["text  on it", "FAIL  the turn failed: acp turn silence timeout"]);
    assert.match(lines[4] ?? "", /^note {2}it wrote to stderr, which paihuo keeps in logs\/:\n {6}\{"jsonrpc": "2\.0", "method": "session\/cancel"/);
    assert.equal(lines[5], "ok    the process ended when it was told to stop");
  });

  test("leaves after its only turn is fine", async (t) => { // Whether somebody still had to tell it depends on the moment.
    const { isFine, lines } = await checked(t, { script: 'open; say "RESULT: x"; over', multi_turn: false }, "x", 1);
    assert.deepEqual([isFine, lines.includes("ok    RESULT: x")], [true, true]);
  });
});
