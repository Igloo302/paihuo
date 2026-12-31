import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { describe, test } from "node:test";

import { SaidText, listenAnew } from "../src/core/acp-said.ts";
import { AcpError, endOfTurn, loginWords, messageIn, optionFor, replyTo, versionProblem, waysIn } from "../src/core/acp-words.ts";
import { conclusionFrom } from "../src/core/conclusion.ts";
import { withFields } from "../src/core/frozen.ts";
import { Logs } from "../src/core/logs.ts";
import { LimitedLog } from "../src/os/files.ts";
import { isJsonList, isJsonObject, parsePythonJson, writeJson } from "../src/os/json.ts";
import type { JsonObject, JsonValue } from "../src/os/json.ts";
import { acpVectors } from "./acp-help.ts";
import { installation } from "./core-help.ts";

function objectIn(text: string): JsonObject {
  const found = parsePythonJson(text);
  assert.ok(isJsonObject(found), text);
  return found;
}

describe("what an agent says about itself", () => {
  test("the version of ACP that it wants", () => {
    for (const { info, said } of acpVectors.versions) assert.equal(versionProblem(parsePythonJson(info)), said, info);
  });

  test("how it can open an old conversation", () => {
    for (const { info, ways } of acpVectors.ways) assert.deepEqual(waysIn(parsePythonJson(info)), ways, info);
  });

  test("an error, and what it means for its conversation", () => {
    for (const { error, said, lost, unknown } of acpVectors.errors) {
      const found = new AcpError(parsePythonJson(error));
      assert.deepEqual([found.message, found.isLost, found.isUnknown], [said, lost, unknown], error);
    }
  });

  test("how somebody can log in", () => {
    for (const { methods, said } of acpVectors.logins) {
      const found = parsePythonJson(methods);
      const error = new AcpError(new Map<string, JsonValue>([["code", -32000], ["message", "m"]]));
      assert.ok(error.needsLogin);
      assert.equal(loginWords(error, isJsonList(found) ? found : []), said, methods);
    }
    assert.equal(new AcpError(null).needsLogin, false);
  });
});

test("which lines are messages", () => {
  for (const { line, message } of acpVectors.lines) {
    const found = messageIn(Buffer.from(line, "latin1"));
    assert.equal(found && writeJson(found), message && writeJson(parsePythonJson(message)), line);
  }
});

describe("what an agent asks for", () => {
  test("a permission is given or refused as the target has it", () => {
    for (const { options, work, readonly } of acpVectors.options) {
      const found = parsePythonJson(options);
      assert.deepEqual([optionFor(found, "work"), optionFor(found, "readonly")], [work, readonly], options);
    }
  });

  test("the answer has its id, as it was, and everything else is unknown", () => {
    for (const { message, answer } of acpVectors.asked) {
      const found = replyTo(objectIn(message), "work");
      assert.equal(found === null ? null : writeJson(found), answer && writeJson(parsePythonJson(answer)), message);
    }
  });

  test("nothing is allowed while nobody has asked for anything", () => {
    const { message = "" } = acpVectors.asked[0] ?? {};
    assert.equal(writeJson(replyTo(objectIn(message), null)), '{"jsonrpc": "2.0", "id": 1, "result": {"outcome": {"outcome": "cancelled"}}}');
  });
});

test("the words of a turn, its open tools and its end", async (t) => {
  const logs = new Logs(installation(t, null).folder);
  for (const [n, { updates, stop, log: wanted, tools, fields }] of acpVectors.turns.entries()) {
    const sid = `acp-${n}`;
    const said = new SaidText(new LimitedLog(logs.output(sid)), null);
    const list = parsePythonJson(updates);
    for (const update of isJsonList(list) ? list : []) if (isJsonObject(update)) await said.hear(update);
    said.end();
    const text = await logs.read(sid);
    assert.equal(text, wanted, updates);
    assert.equal(said.hasOpenTool, tools.length > 0, updates);
    const found = endOfTurn(parsePythonJson(stop), text);
    const settled = { ...found, result: conclusionFrom(withFields(undefined, found), text) };
    const { activity, preview, result } = JSON.parse(fields) as Record<string, unknown>;
    assert.deepEqual(settled, { activity, preview, result }, `${updates} ${stop}`);
  }
});

test("the next turn never begins with the words of the last one in its log", async (t) => {
  const { log } = installation(t, null);
  const words = objectIn('{"sessionUpdate": "agent_message_chunk", "content": "new"}');
  // On a full disk a file cannot always be emptied, but removed. So it is with one that nobody may write to.
  for (const mode of [0o600, 0o400]) {
    const path = log(`acp-${mode}.md`);
    writeFileSync(path, "RESULT: old\n", { mode });
    const { said, fault } = listenAnew(path, null);
    await said.hear(words);
    said.end();
    assert.deepEqual([fault, readFileSync(path, "utf8")], [null, "new"]);
  }
  mkdirSync(log("acp-x.md"));
  assert.match(String(listenAnew(log("acp-x.md"), null).fault?.error), /EISDIR/);
});
