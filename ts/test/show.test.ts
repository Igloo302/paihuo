import assert from "node:assert/strict";
import * as fs from "node:fs";
import { describe, test } from "node:test";

import { fitted } from "../src/core/fitted.ts";
import { Logs } from "../src/core/logs.ts";
import { conclusionAnswer, showAnswer } from "../src/core/show.ts";
import type { Writable } from "../src/os/json.ts";
import { countCharacters } from "../src/os/text.ts";
import { entryOf, installation } from "./core-help.ts";

// How a text is cut is in the vectors, see core.test.ts.

interface Shown {
  readonly sid: string;
  readonly markdown?: string;
  readonly items: readonly { readonly text: string }[];
  readonly truncated?: boolean;
  readonly files?: readonly string[];
}

describe("a page of the output", () => {
  test("always has at most 6000 characters and is JSON", async (t) => {
    const line = 'words "\u{1f600}\\ \t'.repeat(9);
    for (const count of [1, 40, 60, 80, 2000]) {
      const { folder } = installation(t, null, { "cli-x.md": `${line}\n`.repeat(count) });
      for (const [limit, offset] of [[null, 0], [0, 0], [5, 3], [100, 1], [Infinity, 0], [10, Infinity]] as const) {
        const { body } = await showAnswer("cli-x", entryOf({}), new Logs(folder), false, limit, offset);
        const stdout = String(body["stdout"]);
        assert.ok(countCharacters(stdout) <= 6000);
        const said = JSON.parse(stdout) as Shown;
        assert.equal(said.sid, "cli-x");
        assert.ok(said.items.every(({ text }) => text === line));
        if (!said.truncated) {
          const end = Math.max(0, count - offset);
          assert.equal(said.items.length, Math.min(limit ?? 20, end));
        }
      }
    }
  });

  test("the files come only if there are some", async (t) => {
    const { folder } = installation(t, null);
    const files = async (given: unknown) => {
      const { body } = await showAnswer("cli-x", entryOf({ files: given }), new Logs(folder), false, null, 0);
      return (JSON.parse(String(body["stdout"])) as Shown).files;
    };
    assert.deepEqual(await files(["/a", 5, "", null, "/b"]), ["/a", "/b"]);
    for (const none of [[], ["", 5], "/a", null]) assert.equal(await files(none), undefined);
  });

  test("a log of 30 MB does not take long", async (t) => {
    const { folder } = installation(t, null, { "cli-x.md": "派活 and more words\n".repeat(1_200_000) });
    const began = performance.now();
    const { body } = await showAnswer("cli-x", entryOf({}), new Logs(folder), false, null, 0);
    assert.equal((JSON.parse(String(body["stdout"])) as Shown).items.length, 20);
    assert.ok(performance.now() - began < 10_000);
  });

  test("is as long as it may be, and no longer", () => {
    /** Items whose JSON has so many characters each. */
    const page = (...sizes: number[]): string => fitted(new Map([["items", sizes.map((size) => ({ text: "x".repeat(size - 12) }))]]));
    assert.deepEqual([page(5987).length, page(5987).includes("truncated"), page(5988).includes("truncated")], [6000, false, true]);
    // Each item counts with the ", " after it, also the last one, and what is around them has 32 characters.
    const kept = (...sizes: number[]): number => (JSON.parse(page(6000, ...sizes)) as Shown).items.length;
    assert.deepEqual([kept(2968, 2996), kept(2969, 2996)], [2, 1]);
    const leftOut = Object.fromEntries(Array.from({ length: 7000 }, (_, n) => [n, undefined]));
    assert.equal(fitted(new Map([["more", leftOut]])), '{"more": {}}');
  });

  test("a very large item is not written down to learn that it has no place", () => {
    let looks = 0;
    const picture = {
      get data() {
        looks += 1;
        return "x";
      },
    };
    const large = { text: "a picture", content: Array<Writable>(100_000).fill(picture) };
    const none = '{"sid": "a", "items": [], "truncated": true}';
    assert.equal(fitted(new Map<string, Writable>([["sid", "a"], ["items", [{ text: "first" }, large]]])), none);
    assert.equal(fitted(new Map<string, Writable>([["sid", "a"], ["items", []], ["more", large]])), none);
    assert.ok(looks < 100_000, `${looks}`);
  });
});

describe("while a turn runs", () => {
  const json = entryOf({ kind: "cli", activity: "processing", session: "s", extract: "json-field:text" });

  test("JSON that nobody wants to read is not shown", async (t) => {
    const { folder, log } = installation(t, null, { "cli-x.md": '{"id": 1}\n' });
    const markdown = async (isRunning: boolean) => {
      const { body } = await showAnswer("cli-x", json, new Logs(folder), isRunning, null, 0);
      return (JSON.parse(String(body["stdout"])) as Shown).markdown;
    };
    assert.deepEqual([await markdown(true), await markdown(false)], ["", '{"id": 1}\n']);
    fs.appendFileSync(log("cli-x.md"), '{"text": "words"}\n{"te');
    assert.deepEqual([await markdown(true), await markdown(false)], ["words", "words"]);
  });

  test("a conclusion is preliminary, and that of a command may be half a line", async (t) => {
    const { folder } = installation(t, null, { "cli-x.md": "RESULT: hal" });
    const found = async (kind: string, isRunning: boolean) => {
      const entry = entryOf({ kind, activity: "processing", result: "old", duration_sec: null, files: ["/x"] });
      return (await conclusionAnswer("cli-x", entry, new Logs(folder), isRunning)).body;
    };
    const rest = { exit_code: 0, stderr: "", duration_sec: null, process_exit_code: null };
    assert.deepEqual({ ...(await found("cli", true)) }, { ...rest, found: false, result: "" });
    assert.deepEqual({ ...(await found("cli", false)) }, { ...rest, found: true, result: "hal" });
    assert.deepEqual({ ...(await found("acp", true)) }, { ...rest, found: true, result: "hal" });
  });
});
