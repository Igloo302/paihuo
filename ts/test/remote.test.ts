import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { RemoteError, askRemote, checkStatus, meaningOf, tokenFor, withoutToken } from "../src/core/remote.ts";
import type { Access } from "../src/core/remote.ts";
import { systemClock } from "../src/os/clock.ts";
import { originOf } from "../src/os/url.ts";
import { VERSION } from "../src/version.ts";
import { Far, Raw, a2aVectors } from "./a2a-help.ts";
import { folder } from "./help.ts";
import { freePort } from "./http-help.ts";

const root = process.getuid?.() === 0;
const [NEAR, AWAY] = ["http://127.0.0.1:1/", "https://box.example/"];
const access = (more: Partial<Access>): Access => ({ url: NEAR, tokenEnv: null, tokenFile: null, allowHttp: false, ...more });

async function problemOf(work: () => unknown): Promise<string> {
  try {
    await work();
  } catch (error) {
    assert.ok(error instanceof RemoteError, String(error));
    return error.message;
  }
  assert.fail("there is no problem");
}

function place(t: TestContext, environment: Readonly<Record<string, string>> = {}) {
  const base = folder(t);
  const home = join(base, "home");
  fs.mkdirSync(home);
  const parts = { folder: base, home, environment, ownKey: null };
  const write = (name: string, words: string | Buffer): void => fs.writeFileSync(join(base, name), words);
  return { base, parts, write, token: (more: Partial<Access>, others = {}) => tokenFor(access(more), { ...parts, ...others }) };
}

describe("the token for a target", () => {
  test("comes from a variable or from the first line of a file", async (t) => {
    const { base, write, token } = place(t, { TOKEN: " t-1\n" });
    for (const end of ["\n", "\r\n", "\r", "\nsecond line", ""]) {
      write("file", ` t-2\t${end}`);
      assert.equal(await token({ tokenFile: "file" }), "t-2", JSON.stringify(end));
    }
    write("home/file", "t-3");
    assert.equal(await token({ tokenEnv: "TOKEN" }), "t-1");
    assert.equal(await token({ tokenFile: "~/file" }), "t-3");
    assert.equal(await token({ tokenFile: join(base, "file") }), "t-2");
    assert.equal(await token({}), null);
  });

  test("or it cannot be read, and the reason does not quote the config", { skip: root }, async (t) => {
    const { base, write, token } = place(t, { EMPTY: " ", WORDS: "two words", ODD: "pr\u00fcfe" });
    const [unset, bad] = ["the environment variable named in token_env is not set", "the token has characters that cannot be sent"];
    for (const [tokenEnv, words] of [["EMPTY", unset], ["NONE", unset], ["toString", unset], ["__proto__", unset], ["WORDS", bad], ["ODD", bad]] as const) {
      assert.equal(await problemOf(() => token({ tokenEnv })), words, tokenEnv);
    }
    write("blank", "\nsecond line");
    write("mark", "\ufefft-1");
    write("broken", Buffer.from([0x74, 0xff]));
    write("long", "x".repeat(70_000));
    write("locked", "t-1");
    fs.chmodSync(join(base, "locked"), 0);
    const cannot = "token_file cannot be read: ";
    for (const [tokenFile, words] of [
      ["blank", "token_file is empty"], ["mark", bad], ["broken", bad], ["none", `${cannot}No such file or directory`], ["a\0b", `${cannot}embedded null byte`],
      ["home", `${cannot}it is not a file`], ["locked", `${cannot}Permission denied`], ["blank/x", `${cannot}Not a directory`], ["long", `${cannot}its first line is too long`],
    ] as const) {
      assert.equal(await problemOf(() => token({ tokenFile })), words, tokenFile);
    }
  });

  test("needs TLS on its way to another machine, unless somebody allows that", async (t) => {
    const { token } = place(t, { TOKEN: "t-1" });
    const tokenEnv = "TOKEN";
    for (const url of ["http://box/", "http://127.0.0.1.example/", "http://0.0.0.0/", "http://127.1/", "HTTP://BOX"]) {
      assert.match(await problemOf(() => token({ url, tokenEnv })), /^a token does not go to another machine over plain http; use https, or set allow_http/);
      assert.equal(await token({ url, tokenEnv, allowHttp: true }), "t-1");
      assert.equal(await token({ url }), null); // Without one there is nothing to protect.
    }
    for (const url of ["https://box/", "HTTPS://box", "http://localhost:1", "http://[::1]:1", NEAR]) assert.equal(await token({ url, tokenEnv }), "t-1", url);
  });

  test("is never the key of this paihuo, unless it stays on this machine", async (t) => {
    const { base, write, token } = place(t, { TOKEN: "own" });
    const ownKey = { is: (text: string) => text === "own", file: join(base, "key") };
    write("key", "newer"); // It counts also if paihuo runs with the one before it.
    fs.linkSync(join(base, "key"), join(base, "copy"));
    fs.symlinkSync("key", join(base, "link"));
    const own = "the token is the key of this paihuo, which stays here";
    for (const source of [{ tokenEnv: "TOKEN" }, { tokenFile: "key" }, { tokenFile: "copy" }, { tokenFile: "link" }]) {
      for (const url of [AWAY, "http://box/"]) assert.equal(await problemOf(() => token({ ...source, url, allowHttp: true }, { ownKey })), own);
      assert.ok(await token(source, { ownKey }));
    }
    write("other", "t-1");
    assert.equal(await token({ tokenFile: "other", url: AWAY }, { ownKey }), "t-1");
  });

  test("is taken out of what the other side says", () => {
    for (const { token, text, clean } of a2aVectors.tokens) assert.equal(withoutToken(text, token), clean, text);
    assert.equal(withoutToken("a token", "token"), "a [token]");
  });
});

describe("a question", () => {
  const ask = (port: number, more: object = {}) => {
    const question = { to: originOf(`http://127.0.0.1:${port}`), path: "/a?b", token: null, limitMs: 5000, most: 1000, ...more };
    return askRemote(question, systemClock);
  };

  test("what goes out", async (t) => {
    const far = await Far.listening(t);
    far.cards.set("/a?b", { fine: true });
    const answer = await ask(far.port, { token: "t-1", more: { "X-More": "1" } });
    assert.deepEqual([answer.status, answer.body.toString()], [200, '{"fine":true}']);
    await ask(far.port, { body: { id: 1, method: "x", params: { text: "\u6d3e\ud83d" } } });
    const [get, post] = far.heard;
    const always = { accept: "application/json", "user-agent": `paihuo/${VERSION}`, host: `127.0.0.1:${far.port}`, "accept-encoding": "identity", connection: "close" };
    assert.deepEqual(get, { method: "GET", path: "/a?b", body: "", headers: { ...always, "x-more": "1", authorization: "Bearer t-1" } });
    const body = '{"id": 1, "method": "x", "params": {"text": "\u6d3e\ufffd"}}';
    const length = String(Buffer.byteLength(body));
    assert.deepEqual(post, { method: "POST", path: "/a?b", body, headers: { ...always, "content-type": "application/json", "content-length": length } });
  });

  test("whether the other side may have done something with it", async (t) => {
    const far = await Far.listening(t);
    const failure = async (more: object = {}, port = far.port): Promise<unknown> => {
      const error = await ask(port, more).then(() => assert.fail(), (reason: unknown) => reason);
      assert.ok(error instanceof RemoteError, String(error));
      return [error.message.split(": ")[0], error.how, error.again];
    };
    far.cards.set("/gone", new Raw());
    far.cards.set("/slow", async () => new Promise<never>(() => undefined));
    far.cards.set("/large", new Raw(200, "x".repeat(2000)));
    assert.deepEqual(await failure({}, await freePort()), ["cannot connect", "refused", true]);
    assert.deepEqual(await failure({ path: "/gone" }), ["no answer", "lost", true]);
    assert.deepEqual(await failure({ path: "/slow", limitMs: 1000 }), ["no answer", "late", true]);
    assert.deepEqual(await failure({ path: "/large" }), ["the answer is larger than 1000 bytes", "", false]);
    assert.deepEqual(await failure({ signal: AbortSignal.abort() }), ["stopped", "stopped", false]);
    const before = far.heard.length;
    for (const limitMs of [0, -5]) assert.deepEqual(await failure({ limitMs }), ["no answer", "refused", false]);
    assert.equal(far.heard.length, before);
  });

  test("what a status means", async () => {
    for (const { status, text, fault } of a2aVectors.replies) {
      if (text !== "" || fault === null) continue;
      if (status >= 200 && status < 300) checkStatus(status);
      else {
        const { error, how, again } = fault;
        assert.equal(await problemOf(() => checkStatus(status)), error);
        assert.throws(() => checkStatus(status), { how, again }, String(status));
      }
    }
    assert.deepEqual([200, 400, 429, 500, 503].map((status) => meaningOf(status).how), ["", "", "refused", "", "refused"]);
  });
});

test("the server that a token goes to is the one in the config", async (t) => {
  // Two names of one machine are two places: the certificate of one says nothing about the other.
  const far = await Far.listening(t);
  const question = { path: "/", token: "t-1", limitMs: 5000, most: 100 };
  for (const url of [`HTTP://LocalHost:0${far.port}/x`, `http://127.0.0.1:${far.port}`]) await askRemote({ ...question, to: originOf(url) }, systemClock);
  assert.deepEqual(far.heard.map(({ headers }) => headers.host), [`localhost:${far.port}`, `127.0.0.1:${far.port}`]);
});
