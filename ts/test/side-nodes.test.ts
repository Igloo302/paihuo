/** paihuo.py and the new version side by side, with other machines. See side-cli.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Raw } from "./a2a-help.ts";
import { until } from "./help.ts";
import { freePort } from "./http-help.ts";
import { Box, said } from "./node-help.ts";
import { Pair, python } from "./side-cli-help.ts";

/** Goes on until it is ended, and says how many messages it has had. */
const ECHO = `open; n=1; while :; do t=\${line#*'"text": "'}; t=\${t%'"}]}}'}; say "$n $t\\nRESULT: $n $t"; over; n=$((n+1)); hear; done`;
const HANGS = 'open; say "up\\n"; mine=$id; hear; id=$mine; over cancelled; hear';

/** Each version is the node of itself and of the other one, under the same names on both sides. */
function eachAsNode(pair: Pair, more: readonly object[] = []): void {
  const rows = (self: 0 | 1, other: 0 | 1): object[] => {
    const nodes = Object.entries({ self, other }).map(([name, n]) => ({ name, url: pair.address(n).url, token_file: pair.address(n).keyFile }));
    return [...nodes, ...more];
  };
  pair.write("nodes.json", rows(0, 1), rows(1, 0));
}

/** Waits until no session runs on either side. Not with /wait: there paihuo.py looks only every three seconds. */
async function quiet(pair: Pair): Promise<void> {
  await until("nothing runs any more", async () => {
    await new Promise((resolve) => setTimeout(resolve, 100)); // Each look asks four servers for all that they have.
    return (await pair.bodies("GET", "/sessions")).every((body) => !body.includes('\\"processing\\"'));
  }, 60_000);
}

async function begun(t: TestContext): Promise<Pair> {
  const pair = new Pair(t, {});
  pair.speak({ echo: ECHO, hangs: HANGS, refusal: 'open; say "no\\n"; over refusal; hear' }, [{ name: "ways-resume", ...python("stub_acp_memory", "./memory", "resume") }]);
  await pair.begin();
  return pair;
}

test("sessions on each version as the node of itself and of the other one", async (t) => {
  const pair = await begun(t);
  const off = { url: `http://127.0.0.1:${await freePort()}`, token_file: "api-key.txt" };
  eachAsNode(pair, [{ name: "off", ...off }, { name: "bad", ...off, token_file: "none" }, { name: "refused", ...off, token: "x" }]);
  const lists = async (): Promise<void> => {
    for (const path of ["/health", "/targets", "/sessions", "/pending"]) assert.equal(await pair.ask("GET", path), 200);
  };
  for (const way of ["self", "other"]) {
    const targets = ["cli:echo", "cli:fail", "cli:json", "cli:none", "cli:talks", "acp:echo", "acp:refusal"];
    for (const target of targets) await pair.start(`${way}-${target.slice(4)}`, `${way}/${target}`, target === "cli:json" ? '{"out": {"text": "RESULT: \\u6d3e"}}' : `派活 "$HOME" \\ ${target}`, { run: way, report: target === "cli:echo" });
    await quiet(pair);
    for (const target of targets) {
      const sid = `$${way}-${target.slice(4)}`;
      for (const path of ["/wait?sid=", "/show?sid=", "/show?limit=1&offset=1&sid=", "/show?extract=result&sid=", "/show?extract=all&sid=", "/wait?summary=0&sids="]) await pair.ask("GET", `${path}${sid}`);
    }
    for (const more of ["", "&summary=1"]) await pair.ask("GET", `/wait?run=${way}${more}`);
    for (const name of ["echo", "talks", "json"]) await pair.ask("POST", "/send", { sid: `$${way}-${name}`, text: "RESULT: more", steer: true, model: "m" });
    await quiet(pair);
    await pair.ask("GET", `/wait?sids=${targets.map((target) => `$${way}-${target.slice(4)}`).join(",")}`);
    await lists();
    for (const [path, name] of [["stop", "echo"], ["send", "echo"], ["resume", "echo"], ["archive", "echo"], ["archive", "fail"], ["send", "fail"], ["restart", "talks"], ["stop", "none"]] as const) {
      await pair.ask("POST", `/${path}`, { sid: `$${way}-${name}`, text: "x" });
    }
    await pair.start(`${way}-up`, `${way}/acp:hangs`);
    assert.equal(await pair.ask("POST", "/send", { sid: `$${way}-up`, text: "too early" }), 409);
    await pair.ask("GET", `/wait?timeout=1&sid=$${way}-up`);
    assert.equal(await pair.ask("POST", "/stop", { sid: `$${way}-up` }), 200);
    for (const path of ["/wait?sid=$", "/show?extract=result&sid=$"]) await pair.ask("GET", `${path}${way}-up`);
    // The node says what is wrong with a task.
    for (const fields of [{ target: "cli:nope" }, { target: "nope:nope" }, { report: [1] }, { folder: "relative" }, { folder: "~/none" }, { folder: 5 }, { model: "" }, { text: "" }, { text: null }, { target: "" }, { target: `${way}/cli:echo` }, { run: " " }]) {
      const { target = "cli:echo", ...more } = fields as { target?: string };
      await pair.ask("POST", "/start", { text: "x", target: `${way}/${target}`, ...more });
    }
    for (const sid of ["cli-none", "acp-000000", "x y/&?", "claude"]) for (const path of ["wait?timeout=1&", "show?", "show?extract=result&"]) await pair.ask("GET", `/${path}sid=${encodeURIComponent(`${way}/${sid}`)}`);
    await pair.start(`${way}-folder`, `${way}/cli:where`, "x", { folder: pair.project, model: "m" });
    await quiet(pair);
    await pair.ask("GET", `/show?sid=$${way}-folder`);
  }
  for (const name of ["off", "bad", "refused", "none"]) {
    await pair.ask("POST", "/start", { target: `${name}/cli:echo`, text: "x" });
    for (const path of ["send", "stop", "archive", "resume"]) await pair.ask("POST", `/${path}`, { sid: `${name}/cli-1`, text: "x" });
    for (const path of ["show?", "wait?timeout=1&", "wait?timeout=1&sids=$self-echo&"]) await pair.ask("GET", `/${path}sid=${name}/cli-1`);
    await pair.ask("GET", `/wait?timeout=1&sids=$self-echo,${name}/cli-1,cli-none`);
  }
  await pair.end();
});

test("a batch over several machines", async (t) => {
  const pair = await begun(t);
  eachAsNode(pair, [{ name: "off", url: `http://127.0.0.1:${await freePort()}`, token_file: "api-key.txt" }]);
  const tasks = [
    { target: "self/cli:echo", report: true }, { target: "other/acp:echo", text: "RESULT: far", folder: pair.project, id: "far" }, { target: "cli:echo", model: "m" }, { target: "other/cli:fail", effort: "e" },
    { target: "off/cli:echo" }, { target: "self/cli:nope" }, { target: "other/self/cli:echo" }, { target: "other/acp:hangs", timeout: 1 }, { target: "none/cli:echo" }, { target: "other/cli:where", folder: "relative" },
  ];
  assert.equal(await pair.ask("POST", "/start", { run: "all", text: "派活", tasks, max_concurrent: 1, wait: true, timeout: 60 }, "all"), 200);
  await quiet(pair);
  for (const more of ["", "&summary=0"]) assert.equal(await pair.ask("GET", `/wait?run=all${more}`), 200);
  // Other machines are gone from the file. What the batch knows it still tells.
  pair.write("nodes.json", [], []);
  await pair.ask("GET", "/wait?run=all&timeout=1");
  await pair.ask("GET", "/wait?sids=$all-t1,$all-far,$all-t3&timeout=1");
  for (const path of ["/show?sid=$all-t1", "/wait?timeout=1&sid=$all-far", "/targets"]) await pair.ask("GET", path);
  eachAsNode(pair);
  // A label stands for the sessions after a restart, and those on nodes are still there.
  await pair.end("SIGKILL");
  await pair.begin(true);
  eachAsNode(pair);
  for (const more of ["", "&summary=1"]) await pair.ask("GET", `/wait?run=all&timeout=20${more}`);
  await pair.end();
});

test("conversations on nodes go on under the other version, on either side", async (t) => {
  const pair = await begun(t);
  eachAsNode(pair);
  const targets = ["self/cli:ours", "other/cli:ours", "self/acp:ways-resume", "other/acp:ways-resume"];
  for (const [n, target] of targets.entries()) await pair.start(`talk-${n}`, target, "one", { run: "talks" });
  await quiet(pair);
  await pair.start("cut", "other/acp:hangs", "x", { run: "cut" });
  for (const [turned, signal] of [[true, "SIGTERM"], [false, "SIGKILL"]] as const) {
    await pair.end(signal);
    await pair.begin(turned);
    eachAsNode(pair);
    for (const [n] of targets.entries()) assert.equal(await pair.ask("POST", "/send", { sid: `$talk-${n}`, text: "again" }), 200);
    await quiet(pair);
    for (const path of ["/wait?run=talks&summary=1", "/wait?run=cut&summary=1", "/wait?run=talks", ...targets.map((_, n) => `/show?sid=$talk-${n}`)]) assert.equal(await pair.ask("GET", path), 200);
  }
  await pair.end();
});

test("nodes that are broken, hostile or slow", async (t) => {
  const pair = await begun(t);
  const box = await Box.listening(t);
  const other = await Box.listening(t);
  const entry = { url: box.url, token_file: "box.token" };
  pair.keep("box.token", `${box.key}\n`);
  const nodes = [{ name: "box", ...entry }, { name: "fast", url: other.url, token_file: "fast.token" }];
  pair.keep("fast.token", other.key);
  pair.write("nodes.json", nodes, nodes);
  other.change("cli-1", { attention: "question" });
  const row = { exit_code: 0, stderr: "", sid: "cli-9", stdout: '{"sid": "cli-9", "targets": [{"id": "gemini:web", "tier": 5}, 5, {"id": ""}], "sessions": [{"sid": "cli-9", "mine": 5, "more": {"2": 1, "1": 1.0}}, {"sid": 5}]}' };
  const whole = JSON.stringify(row);
  const escaped = [...box.key].map((char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`).join("");
  const hidden = `{"error": "Bearer ${box.key}", "sid": "cli-${box.key}", "stderr": "${escaped}", "stdout": "{\\"sid\\": \\"${escaped.replaceAll("\\", "\\\\")}\\"}", "${box.key}": [1]}`;
  const replies: Readonly<Record<string, Raw>> = {
    "a good answer": new Raw(200, whole), "no answer": new Raw(), "half an answer": new Raw(200, whole, { "Content-Length": "900" }), "a redirect": new Raw(307, whole, { Location: `${other.url}/targets` }),
    ...Object.fromEntries([201, 204, 299, 400, 401, 403, 404, 409, 410, 429, 500, 503, 599].map((status) => [`status ${status}`, new Raw(status, status === 204 ? "" : JSON.stringify({ ...row, error: `e ${status}` }))])),
    "a proxy": new Raw(502, "<html>"), "no such page": new Raw(404, "<html>"), "another kind of JSON": new Raw(200, "[1]"), nothing: new Raw(200, ""), "no UTF-8": new Raw(200, Buffer.from([0xff, 0xfe])),
    "a number that is none": new Raw(200, '{"exit_code": NaN}'), "far too deep": new Raw(200, `{"a": ${"[".repeat(50_000)}`), "far too large": new Raw(200, `{"stdout": "${"x".repeat(5_000_000)}"}`),
    "far too many values": new Raw(200, `{"a": [${"0,".repeat(500_001)}0]}`), "our own key": new Raw(200, hidden), "our own key in an error": new Raw(500, hidden), "a missing session": said(404, { error: "sid not found" }),
  };
  for (const [name, reply] of Object.entries(replies)) {
    for (const path of ["/start", "/send", "/stop", "/show", "/targets", "/sessions"]) box.script(path, reply);
    const count = box.heard.length;
    for (const [method, path, body] of [
      ["POST", "/start", { target: "box/cli:x", text: name }], ["POST", "/send", { sid: "box/cli-1", text: "x" }], ["POST", "/stop", { sid: "box/cli-1" }], ["GET", "/show?sid=box/cli-1", ""], ["GET", "/show?extract=result&sid=box/cli-1", ""],
      ["GET", "/targets", ""], ["GET", "/sessions", ""],
    ] as const) await pair.ask(method, path, body);
    assert.equal(box.heard.length - count, 14, `${name}: each version asks once each time`);
    await pair.ask("POST", "/start", { run: `batch: ${name}`, tasks: [{ target: "box/cli:x", text: name, timeout: 1 }], wait: true, timeout: 20 });
  }
  // What a wait makes of them. After some of them it asks again until its time is up.
  for (const name of ["a proxy", "status 500", "status 401", "a missing session", "a good answer", "our own key"]) {
    box.script("/wait", replies[name] ?? null);
    for (const path of ["sid=box/cli-1", "sids=box/cli-1,fast/cli-1"]) await pair.ask("GET", `/wait?timeout=1&${path}`);
  }
  box.script("/wait", null).script("/targets", () => new Promise<never>(() => undefined));
  await pair.ask("GET", "/targets");
  await pair.compareFiles();
  await pair.end();
  assert.ok(![...box.heard, ...other.heard].some(({ headers }) => headers["x-paihuo-hop"] !== "1"));
});
