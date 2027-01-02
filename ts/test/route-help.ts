/** What the tests of the routes need: requests that nobody has sent, and a Core that answers or listens. */

import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Caller } from "../src/core/core.ts";
import { Key, keyAuthenticator } from "../src/ingress/admit.ts";
import { routes } from "../src/ingress/http.ts";
import type { Handler, Reply, Request } from "../src/ingress/reply.ts";
import { installation } from "./core-help.ts";
import { httpVectors } from "./http-help.ts";

export const KEY = "the-key-of-this-test";
const OVER = { activity: "done", result: "fine", expired: true, settled: true };
export const ENTRY = { target: "acp:mock", kind: "acp", at: "2026-12-24T01:02:03Z", ...OVER };

export interface Asked {
  readonly headers?: Readonly<Record<string, string>>;
  readonly body?: string | Buffer | null;
  /** The Authorization header; by default the right one, null for none. */
  readonly key?: string | null;
  /** By default nobody leaves. */
  readonly gone?: AbortSignal;
}

export function request(method: string, target: string, { headers = {}, body = "", key = `Bearer ${KEY}`, gone = new AbortController().signal }: Asked = {}): Request {
  const all = new Map(Object.entries(headers).map(([name, value]) => [name.toLowerCase(), value]));
  if (key !== null) all.set("authorization", key);
  return {
    method,
    target,
    port: 8977,
    gone,
    header: (name) => all.get(name.toLowerCase()) ?? null,
    body: async () => (typeof body === "string" ? Buffer.from(body) : body),
  };
}

export interface Ask {
  (method: string, target: string, asked?: Asked): Promise<Reply>;
  /** Of the paihuo that is asked. */
  readonly folder: string;
}

/** Asks a real Core with one session, or some more. */
export async function served(t: TestContext, more: object = {}): Promise<Ask> {
  const logs = { "acp-1.md": "one\ntwo\nRESULT: fine\n" };
  const { folder, clock, say } = installation(t, { sessions: { "acp-1": ENTRY, ...more } }, logs);
  writeFileSync(join(folder, "acp-targets.json"), JSON.stringify(httpVectors.a2a.acp));
  writeFileSync(join(folder, "cli-targets.json"), JSON.stringify(httpVectors.a2a.cli));
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, clock, say, environment: process.env });
  await core.begin();
  t.after(async () => {
    await core.stopAgents();
    await core.end();
  });
  const handler = routesOf(core);
  const ask = async (method: string, target: string, asked?: Asked): Promise<Reply> => {
    const found = await handler(request(method, target, asked));
    assert.ok(!`${found.text}${JSON.stringify(found.headers)}`.includes(KEY));
    return found;
  };
  return Object.assign(ask, { folder });
}

/** The text of an answer, whether it was there at once or not. */
export async function textOf({ text, later }: Reply): Promise<string> {
  return text ?? (await later) ?? "";
}

export function bodyOf({ text }: Reply): Record<string, unknown> {
  return JSON.parse(text ?? "null") as Record<string, unknown>;
}

/** The status and the reason. */
export async function refusal(answer: Promise<Reply>): Promise<readonly [number, unknown]> {
  const found = await answer;
  return [found.status, bodyOf(found)["error"]];
}

/** The routes for the key of these tests. */
export function routesOf(core: Core, say: (line: string) => void = (line) => assert.fail(line)): Handler {
  return routes(core, keyAuthenticator(new Key(KEY)), say);
}

/** A Core that does nothing but write down what it is asked: the method, who asks, and all else. */
export function spy(): { readonly core: Core; readonly seen: [string, Caller, unknown[]][] } {
  const seen: [string, Caller, unknown[]][] = [];
  const get = (_: object, name: string | symbol) => async (caller: Caller, ...others: unknown[]) => {
    seen.push([String(name), caller, others]);
    return { status: 200, body: {} };
  };
  return { core: new Proxy({}, { get }) as Core, seen };
}
