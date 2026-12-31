import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { A2aAgent, PACE, resultIn } from "../src/core/a2a-agent.ts";
import type { Remote } from "../src/core/a2a-remote.ts";
import { RemoteError } from "../src/core/remote.ts";
import type { A2aTarget } from "../src/core/targets.ts";
import { systemClock } from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { parsePythonJson, writeJson } from "../src/os/json.ts";
import { Far, Fault, Raw, a2aVectors, holds, message, task } from "./a2a-help.ts";

const { limits } = a2aVectors;
const UUID = /[0-9a-f]{8}-[0-9a-f-]{27}/g;
const parts = { folder: "/nonexistent", home: "/nonexistent", environment: { TOKEN: "t-1" }, ownKey: null, clock: systemClock, pace: PACE };
const signal = new AbortController().signal;
const targetOf = (url: string, more: Partial<A2aTarget> = {}): A2aTarget => {
  return { name: "far", url, tokenEnv: null, tokenFile: null, allowHttp: false, timeout: 600, ...more };
};
const REMOTE: Remote = { path: "/rpc", version: "1.0", tenant: "", url: "", context: "c", task: "", open: false };

async function problemOf(work: Promise<unknown>): Promise<string> {
  return work.then(() => assert.fail("there is no problem"), (error: unknown) => {
    assert.ok(error instanceof RemoteError, String(error));
    return error.message;
  });
}

test("the limits are those of paihuo.py", () => {
  const { REMOTE_DISCOVER_SEC, REMOTE_CALL_SEC, REMOTE_CANCEL_SEC, REMOTE_SETTLE_SEC, REMOTE_POLL_SEC, REMOTE_POLL_MAX_SEC } = limits;
  const seconds = [REMOTE_DISCOVER_SEC, REMOTE_CALL_SEC, REMOTE_CANCEL_SEC, REMOTE_SETTLE_SEC, REMOTE_POLL_SEC, REMOTE_POLL_MAX_SEC];
  const { discoverMs, callMs, cancelMs, settleMs, pollMs, pollMaxMs } = PACE;
  assert.deepEqual([discoverMs, callMs, cancelMs, settleMs, pollMs, pollMaxMs], seconds.map((sec) => sec * 1000));
});

describe("the card of an agent is read", () => {
  test("from its new or its old address, or from the one that is named", async (t) => {
    const far = await Far.listening(t);
    const [card = null] = [...far.cards.values()];
    for (const [url, path, tried] of [
      ["", "/.well-known/agent-card.json", 1], ["", "/.well-known/agent.json", 2], ["agents/x?v=1", "/agents/x/.well-known/agent-card.json?v=1", 1], ["x.json", "/x.json", 1],
    ] as const) {
      far.cards = new Map([[path, card]]);
      far.heard.length = 0;
      const { remote } = await A2aAgent.meet(parts, targetOf(far.url + url), signal);
      const { context, ...others } = remote;
      assert.match(context, /^[0-9a-f-]{36}$/); // One of our own: it is what we can look for without the id of a task.
      assert.deepEqual(others, { path: "/rpc", version: "1.0", tenant: "", url: far.url + url, task: "", open: false });
      assert.deepEqual([far.heard.length, far.heard.at(-1)?.path, far.heard[0]?.headers["a2a-version"]], [tried, path, "1.0"]);
    }
  });

  test("or it cannot be used, and a token in it is not shown", async (t) => {
    const far = await Far.listening(t);
    const target = targetOf(far.url, { tokenEnv: "TOKEN" });
    for (const [card, words] of [
      [["x"], "invalid Agent Card: not a JSON object"], [new Raw(200, "<html>"), "invalid Agent Card: not a JSON object"], [new Raw(200, "[".repeat(100_000)), "invalid Agent Card: not a JSON object"],
      [new Raw(200, Buffer.from([0x7b, 0xff])), "invalid Agent Card: not a JSON object"], [new Raw(200, " ".repeat(limits.REMOTE_CARD_MAX + 1)), "the answer is larger than 1000000 bytes"],
      [new Raw(500), "HTTP 500"], [new Raw(401), "auth rejected (HTTP 401)"], [new Raw(302, "", { Location: "/rpc" }), "redirect to another address is not followed (HTTP 302)"],
      [new Raw(404), `no Agent Card under ${far.url} (HTTP 404)`], [{}, "no JSON-RPC interface of version 1 or 0.3 (offered: none)"],
      [{ url: "/x", preferredTransport: "Bearer t-1" }, "no JSON-RPC interface of version 1 or 0.3 (offered: Bearer [token] 0.3)"],
    ] as const) {
      far.cards.set("/.well-known/agent-card.json", card);
      assert.equal(await problemOf(A2aAgent.meet(parts, target, signal)), words);
    }
    assert.deepEqual([new Set(far.heard.map(({ headers }) => headers.authorization)), far.calls()], [new Set(["Bearer t-1"]), []]);
    // Without a token that is wanted nobody is asked at all.
    far.heard.length = 0;
    assert.match(await problemOf(A2aAgent.meet(parts, targetOf(far.url, { tokenEnv: "NONE" }), signal)), /^the environment variable/);
    assert.deepEqual(far.heard, []);
  });

  test("in ten seconds at most, whatever the agent does", async (t) => {
    const far = await Far.listening(t);
    const pace = { ...PACE, discoverMs: 300 };
    far.cards.set("/.well-known/agent-card.json", holds);
    const late = /^(no answer|cannot connect): timed out$/;
    assert.match(await problemOf(A2aAgent.meet({ ...parts, pace }, targetOf(far.url), signal)), late);
    // The second address gets what the first one has left.
    const waits: number[] = [];
    const clock: Clock = { now: () => systemClock.now(), date: () => systemClock.date(), after: (ms, call) => (waits.push(ms), systemClock.after(ms, call)) };
    far.cards.set("/.well-known/agent-card.json", async () => {
      await new Promise((resolve) => setTimeout(resolve, 250));
      waits.length = 0;
      return new Raw(404);
    });
    far.cards.set("/.well-known/agent.json", holds);
    assert.match(await problemOf(A2aAgent.meet({ ...parts, clock, pace }, targetOf(far.url), signal)), late);
    assert.ok(Math.max(0, ...waits) <= 60, String(waits));
    const stop = new AbortController();
    const asked = problemOf(A2aAgent.meet(parts, targetOf(far.url), stop.signal));
    setTimeout(() => stop.abort(), 50);
    assert.equal(await asked, "stopped");
  });
});

describe("what goes out", () => {
  test("is what paihuo.py says, in both versions", async (t) => {
    for (const { remote, words, asked, found } of a2aVectors.requests) {
      const far = await Far.listening(t, { version: remote.version === "0.3" ? "0.3" : "1.0" });
      far.script("SendMessage", task("working", { id: "t" })).script("GetTask", task("working", { id: "t" })).script("CancelTask", task("canceled")).script("ListTasks", {});
      const of = (more: Partial<Remote>) => A2aAgent.again(parts, targetOf(far.url), { ...REMOTE, ...remote, ...more }, signal);
      const agent = await of({});
      agent.keep(await agent.say(words, () => 5000), false);
      agent.keep(await agent.look(5000), false);
      assert.equal(await agent.cancel(), true);
      // In the words of Python, also where the order of the fields or a space would not matter.
      const sent = (): string[] => far.heard.splice(0).map(({ body }) => body.replace(UUID, "ID"));
      assert.deepEqual(sent(), asked);
      assert.equal(await (await of({ task: "" })).cancel(), false);
      assert.deepEqual(sent(), found === null ? [] : [found]);
    }
  });

  test("goes to the machine in the config, with the version of the card, and with the token", async (t) => {
    const [far, other] = [await Far.listening(t, { version: "0.3" }), await Far.listening(t)];
    far.cards.set("/.well-known/agent-card.json", { url: `${other.url}deep/rpc?x=1` });
    far.script("SendMessage", message("hi", true));
    const agent = await A2aAgent.meet(parts, targetOf(far.url, { tokenEnv: "TOKEN" }), signal);
    await agent.say("x", () => 5000);
    const [, { path = "", headers = {} } = {}] = far.heard;
    assert.deepEqual([path, headers["a2a-version"], headers.authorization, headers["content-type"]], ["/deep/rpc?x=1", "0.3", "Bearer t-1", "application/json"]);
    assert.deepEqual(other.heard, []);
  });
});

test("which answers are one, and what is wrong with the others", () => {
  for (const { status, text, result, fault } of a2aVectors.replies) {
    const body = text === "\udcff" ? Buffer.from([0xff]) : Buffer.from(text.replace("$ID", "the-id"));
    const what = `${status} ${text}`;
    if (fault === null) assert.equal(writeJson(resultIn({ status, body }, "the-id")), result, what);
    else {
      const { error, how, again, code } = fault;
      const check = (found: unknown): true => {
        assert.ok(found instanceof RemoteError, String(found));
        assert.deepEqual([found.message.toWellFormed(), found.how, found.again, writeJson(found.code)], [error.toWellFormed(), how, again, writeJson(parsePythonJson(code))], what);
        return true;
      };
      assert.throws(() => resultIn({ status, body }, "the-id"), check);
    }
  }
  // Python reads as deep as it can, and that depends on its version.
  const deep = Buffer.from(`{"jsonrpc": "2.0", "id": "x", "result": ${"[".repeat(2000)}${"]".repeat(2000)}}`);
  assert.throws(() => resultIn({ status: 200, body: deep }, "x"), { message: "invalid answer: nested too deeply" });
});

describe("a first message", () => {
  test("goes out once more without its context if the agent wants none of ours", async (t) => {
    const far = (await Far.listening(t)).script("SendMessage", new Fault(-32602, "unknown context"), task("working"));
    const agent = await A2aAgent.meet(parts, targetOf(far.url), signal);
    const answer = await agent.say("x", () => 5000);
    const [first, second] = far.messages();
    assert.ok(first?.["contextId"] && second !== undefined && !("contextId" in second));
    assert.notEqual(first["messageId"], second["messageId"]);
    assert.equal(agent.keep(answer, false), true);
    assert.equal(agent.remote.context, "ctx-of-agent");
  });

  test("but not a second time, not after another error, and not in a conversation that goes on", async (t) => {
    const far = (await Far.listening(t)).script("SendMessage", new Fault(-32602, "too\nlong"));
    assert.equal(await problemOf((await A2aAgent.meet(parts, targetOf(far.url), signal)).say("x", () => 5000)), "too long (-32602)");
    assert.equal(far.messages().length, 2);
    assert.equal(await problemOf((await A2aAgent.again(parts, targetOf(far.url), REMOTE, signal)).say("x", () => 5000)), "too long (-32602)");
    assert.equal(far.messages().length, 3);
    for (const reply of [new Fault(-32603, "boom"), new Fault("-32602"), new Raw(), new Raw(500), new Raw(429), new Raw(200, "x")]) {
      far.script("SendMessage", reply);
      const before = far.messages().length;
      await problemOf((await A2aAgent.meet(parts, targetOf(far.url), signal)).say("x", () => 5000));
      assert.equal(far.messages().length, before + 1); // It could run twice.
    }
  });
});

test("an answer that did not come may still mean work", async (t) => {
  const far = (await Far.listening(t)).script("SendMessage", new Raw());
  const agent = await A2aAgent.meet(parts, targetOf(far.url), signal);
  assert.match(await problemOf(agent.say("x", () => 5000)), /^no answer: .+; the remote agent may still be working$/);
  far.script("SendMessage", holds);
  assert.equal(await problemOf(agent.say("x", () => 1000)), "no answer: timed out; the remote agent may still be working");
  far.close();
  assert.match(await problemOf(agent.say("x", () => 5000)), /^cannot connect: (?!.*may still)/);
});

describe("an agent is asked to stop", () => {
  /** An agent that says nothing gets less time than usual. */
  const cancelled = async (far: Far, more: Partial<Remote> = {}, isMute = false): Promise<boolean> => {
    const pace = isMute ? { ...PACE, cancelMs: 600 } : PACE;
    return (await A2aAgent.again({ ...parts, pace }, targetOf(far.url), { ...REMOTE, ...more }, signal)).cancel();
  };

  test("and only its word that nothing runs any more counts", async (t) => {
    const far = await Far.listening(t);
    for (const [reply, isSure] of [
      [task("canceled"), true], [task("completed"), true], [task("failed"), true], [task("rejected"), true], [message("it is over"), true], [task("working"), false],
      [task("input-required"), false], [new Fault(-32002), false], [new Raw(), false], [new Raw(500), false], [{}, false], [holds, false],
    ] as const) {
      far.script("CancelTask", reply);
      assert.equal(await cancelled(far, { task: "t" }, reply === holds), isSure, JSON.stringify(reply));
    }
    assert.deepEqual(far.calls("CancelTask")[0], { id: "t" });
    assert.deepEqual(far.calls("ListTasks"), []);
  });

  test("of a task without an id: those of our context that are not over", async (t) => {
    const far = (await Far.listening(t)).script("CancelTask", task("canceled"));
    const tasks = [
      task("working", { id: "mine", contextId: "c" }), task("submitted", { id: "too", contextId: "c" }), task("completed", { id: "over", contextId: "c" }),
      task("working", { id: "of-somebody-else", contextId: "other" }), task("working", { id: "nobody's" }), { contextId: "c" }, "x",
    ];
    far.script("ListTasks", { tasks });
    assert.equal(await cancelled(far), true);
    assert.deepEqual([far.calls("ListTasks"), far.calls("CancelTask")], [[{ contextId: "c" }], [{ id: "mine" }, { id: "too" }]]);
    for (const list of [{ tasks: [] }, { tasks: "x" }, {}, null, new Fault(-32601), holds] as const) {
      far.script("ListTasks", list);
      assert.equal(await cancelled(far, {}, list === holds), false);
    }
    far.script("ListTasks", { tasks: [task("working", { contextId: "" })] });
    far.heard.length = 0;
    assert.equal(await cancelled(far, { context: "" }), false); // The list would hold the tasks of everybody.
    assert.deepEqual(far.heard, []);
  });

  test("all of its tasks together have one limit", async (t) => {
    const slow = (): Promise<object> => new Promise((resolve) => setTimeout(resolve, 60, task("canceled")));
    const far = (await Far.listening(t)).script("CancelTask", slow);
    far.script("ListTasks", { tasks: Array.from({ length: 3000 }, (_, n) => task("working", { id: String(n), contextId: "c" })) });
    assert.equal(await cancelled(far, {}, true), false);
    assert.ok(far.calls("CancelTask").length < 20);
  });
});

test("what is kept of an answer", async () => {
  const agent = await A2aAgent.again(parts, targetOf("http://127.0.0.1:1/"), REMOTE, signal);
  const keep = (answer: object, isOpen = false) => {
    const changed = agent.keep(parsePythonJson(JSON.stringify(answer)) as never, isOpen);
    const { task: id, context, open } = agent.remote;
    return [changed, id, context, open];
  };
  assert.deepEqual(keep({ id: "t" }), [true, "t", "c", false]);
  assert.deepEqual(keep({ id: "t", contextId: "c" }), [false, "t", "c", false]);
  assert.deepEqual(keep({ id: "t", contextId: "c2" }, true), [true, "t", "c2", true]);
  for (const contextId of ["", 5, null, "x".repeat(1001)]) assert.deepEqual(keep({ id: "t", contextId }, true), [false, "t", "c2", true]);
  assert.deepEqual(keep({ parts: [] }), [true, "t", "c2", false]);
});
