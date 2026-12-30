/** paihuo.py and the new version side by side, with a stand-in for Vibe Island. What each of its answers means is in island.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { until } from "./help.ts";
import { Pair } from "./side-cli-help.ts";

const SID = "isl-other";
const isl = (n: number): string => `isl-00000${n}`;
const OPEN = "/sbin/launchd\\n/Applications/Vibe Island.app/Contents/MacOS/Vibe Island\\n";
const CLOSED = "/sbin/launchd\\n/bin/zsh\\n";
/** It has a session for each task, and says of them what the test has put into its files. */
const ISLAND = `case "$1 $2" in
  "start --list") cat "$here/targets";;
  "start none") echo "no such target" >&2; exit 2;;
  start*) n=$(cat "$here/count" 2>/dev/null || echo 0); echo $((n+1)) > "$here/count"; printf '{"session": {"id": "isl-00000%s"}, "in": "%s"}' "$((n+1))" "$PWD";;
  sessions*) cat "$here/sessions";;
  show*) cat "$here/show-$2" 2>/dev/null || { echo "no session $2" >&2; exit 4; };;
  *) env | sed 's/=.*//' | grep -E '^(HOME|PAIHUO_.*|TEST_KEPT|FAR_TOKEN)$' | sort | tr '\\n' ' '; printf '<%s>' "$@";;
esac`;
const TARGETS = { v: 1, folders: [{ id: "f", name: "F", path: "/x" }], targets: [{ id: "claude", label: "Claude", models: { models: [{ id: "m", label: "M", x: 1 }] } }] };
const row = (sid: string, activity: string, more: object = {}) => ({ sid, agent: { name: "claude" }, activity, preview: { user: "fix it" }, createdAt: "2026-12-24T01:02:03Z", ...more });
const tool = (name: string, args: object): object => ({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } });
/** Everything that only Vibe Island can answer. */
const ASKS: readonly (readonly ["GET" | "POST", string, object?])[] = [
  ["GET", "/targets"], ["GET", "/sessions"], ["GET", "/pending"], ["GET", "/usage"], ["GET", "/earlier"], ["GET", "/find?q=a+b&timeout=70"], ["GET", "/tasks?pending=1"], ["GET", "/inbox?limit=5"],
  ["GET", `/show?sid=${SID}`], ["GET", `/show?limit=2&sid=${SID}`], ["GET", `/show?extract=result&sid=${SID}`], ["GET", `/wait?timeout=1&sid=${SID}`], ["GET", `/wait?timeout=1&sids=${SID}`],
  ["POST", "/start", { target: "claude", text: "x" }], ["POST", "/send", { sid: SID, text: "x", steer: 1 }], ...["stop", "archive", "resume", "restart"].map((name) => ["POST", `/${name}`, { sid: SID }] as const),
  ["POST", "/mcp", tool("targets", {})], ["POST", "/mcp", tool("usage", {})], ["POST", "/mcp", tool("start", { target: "claude", text: "x" })],
];
/** One for each way to make an answer. All others say in the same way what is wrong, and island.test.ts has that without a process. */
const WAYS = ["/targets", "/usage", `/show?extract=result&sid=${SID}`, `/wait?timeout=1&sid=${SID}`, "/start"];

test("Vibe Island is there, but something is wrong with it", async (t) => {
  for (const programs of [CLOSED, OPEN]) {
    const pair = new Pair(t, {});
    pair.island("echo half; echo no app >&2; exit 1", programs);
    await pair.begin();
    await pair.start("ours", "cli:echo");
    await pair.over("ours");
    const scripts = programs === CLOSED ? ["echo half; echo no app >&2; exit 1", "echo nonsense", "kill -9 $$", "exit 0"] : ["echo half; echo no app >&2; exit 1"];
    for (const [n, script] of scripts.entries()) {
      pair.put("does", script);
      const asks = programs === CLOSED && n === 0 ? ASKS : ASKS.filter(([, path]) => WAYS.includes(path));
      for (const [method, path, body] of asks) await pair.ask(method, path, body);
      await pair.ask("GET", `/wait?timeout=1&sids=${SID},$ours`);
    }
    await pair.ask("GET", "/health");
    pair.put("does", ISLAND);
    await pair.ask("GET", "/health"); // It is remembered.
    pair.asked();
    await pair.compareFiles();
    await pair.end();
  }
});

test("tasks for Vibe Island, from their start to their conclusion", async (t) => {
  const pair = new Pair(t, {});
  pair.island(ISLAND, CLOSED);
  pair.write("a2a-targets.json", ...([0, 1].map(() => [{ name: "far", url: "http://127.0.0.1:1/", token_env: "FAR_TOKEN" }]) as [object, object]));
  pair.put("targets", TARGETS);
  pair.put("sessions", { v: 1, sessions: [row(SID, "processing", { attention: "permission", duration_sec: 5 })] });
  pair.put(`show-${SID}`, { sid: SID, items: Array.from({ length: 90 }, (_, n) => ({ role: "user", text: `line ${n} ${"x".repeat(90)}` })), v: 1 });
  await pair.begin();
  for (const [method, path, body] of ASKS) await pair.ask(method, path, body); // Two of these are tasks.
  for (const path of ["/health", `/show?sid=${SID}&offset=70&limit=3`, "/show?sid=isl-none"]) await pair.ask("GET", path);

  // One with a label, together with one of ours.
  const options = { run: "r", report: true, folder: "~/x", model: "m", effort: "high" };
  await pair.start("alone", "claude", " -派活 \u{1f600}\n", options);
  await pair.start("ours", "cli:echo", "x", { run: "r" });
  assert.equal(await pair.ask("POST", "/start", { target: "none", text: "x", run: "r" }), 200);
  await pair.over("ours");
  const state = (activity: string, more: object = {}): void => pair.put("sessions", [row(SID, "processing"), ...[3, 4, 5, 6].map((n) => row(isl(n), activity, more))]);
  state("processing", { attention: "question" });
  for (const path of ["/sessions", "/pending", "/wait?sid=$alone&timeout=1", "/wait?run=r&timeout=1", "/wait?run=r&summary=1&timeout=1"]) await pair.ask("GET", path);
  const looks = pair.looks();
  const late = ["/wait?sid=$alone&timeout=9", "/wait?run=r&timeout=9", "/wait?run=r&summary=1&timeout=9", `/wait?sids=$alone,$ours,${SID}&timeout=5`].map((path) => pair.ask("GET", path));
  // Both have looked, and do so again after three seconds.
  await until("the first look", () => pair.looks().every((count, n) => count > (looks[n] ?? 0)));
  pair.put(`show-${isl(3)}`, { items: [{ text: "RESULT: painted" }], markdown: "# all\nRESULT: painted twice" });
  state("done", { process_exit_code: 0 });
  await Promise.all(late);

  // Several at once: one has a conclusion, and for one nobody finds it.
  pair.put(`show-${isl(4)}`, { items: [{ summary: "RESULT: FAIL no tests" }] });
  const tasks = [{ target: "claude" }, { target: "none" }, { target: "cli:echo" }, { target: "claude", report: "yes", effort: "e" }];
  assert.equal(await pair.ask("POST", "/start", { run: "b", text: "x", tasks, max_concurrent: 1, wait: true, timeout: 18 }, "b"), 200);
  await pair.ask("GET", "/wait?run=b&timeout=1&summary=0");
  pair.put(`show-${isl(5)}`, { items: [{ text: "RESULT: at last" }] });
  assert.equal(await pair.ask("GET", "/wait?run=b&timeout=9"), 200);
  state("processing");
  assert.equal(await pair.ask("POST", "/start", { run: "short", text: "x", tasks: [{ target: "claude" }], task_timeout: 1, wait: true, timeout: 15 }), 200);

  assert.deepEqual(pair.asked().filter((line) => line.startsWith("start claude")).slice(2, 4), ["start claude  -派活 \u{1f600}", "start claude x"]);
  await pair.compareFiles();

  // What one version has begun, the other one knows.
  await pair.end("SIGKILL");
  await pair.begin(true);
  state("waiting_for_input");
  for (const path of ["/sessions", "/wait?run=r&timeout=1", "/wait?run=b&summary=1&timeout=5", "/wait?sid=$alone&timeout=1"]) await pair.ask("GET", path);
  await pair.start("later", "claude", "x", { run: "r" });
  await pair.ask("POST", "/send", { sid: "$alone", text: "more" });
  await pair.compareFiles();
  pair.asked();
  await pair.end();
});

test("Vibe Island does not answer, and later goes away while somebody waits", async (t) => {
  const pair = new Pair(t, {});
  pair.island("sleep 30");
  await pair.begin();
  await pair.ask("GET", "/health"); // It gives up after five seconds.
  pair.put("does", ISLAND);
  pair.put("sessions", [row(isl(1), "processing")]);
  await pair.start("alone", "claude", "x", { run: "r" });
  const waits = ["/wait?sids=$alone&timeout=20", "/wait?run=r&timeout=20"].map((path) => pair.ask("GET", path));
  await until("the first look", () => pair.looks().every((count) => count > 0));
  await new Promise((resolve) => setTimeout(resolve, 1000)); // The next one comes two seconds later.
  pair.sink();
  assert.deepEqual(await Promise.all(waits), [200, 502]);
  for (const [method, path, body] of ASKS) await pair.ask(method, path, body);
  await pair.ask("GET", "/health");
  await pair.compareFiles();
  await pair.end();
});
