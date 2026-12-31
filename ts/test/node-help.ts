/** What the tests of nodes need: their vectors, a stand-in for the paihuo of another machine, and what core.ts puts together for them. */

import { readFileSync, writeFileSync } from "node:fs";
import * as http from "node:http";
import { join } from "node:path";
import type { TestContext } from "node:test";

import type { Caller } from "../src/core/answer.ts";
import { Nodes } from "../src/core/nodes.ts";
import { PACE } from "../src/core/node-question.ts";
import type { Pace } from "../src/core/node-question.ts";
import { NodeSessions } from "../src/core/node-sessions.ts";
import type { NodeSessionParts } from "../src/core/node-sessions.ts";
import { Store } from "../src/core/store.ts";
import type { StoreParts } from "../src/core/store.ts";
import { Targets } from "../src/core/targets.ts";
import { endForAll, systemClock } from "../src/os/clock.ts";
import { Queue } from "../src/os/queue.ts";
import { Raw } from "./a2a-help.ts";
import type { Heard } from "./a2a-help.ts";
import { installation } from "./core-help.ts";
import type { Installation } from "./core-help.ts";
import type { Parts, Short } from "./help.ts";
import { freePort } from "./http-help.ts";

type Limit =
  | "NODE_LIST_SEC" | "NODE_CALL_SEC" | "NODE_WAIT_SEC" | "NODE_GRACE_SEC" | "NODE_RETRY_SEC" | "NODE_REASON_MAX" | "NODE_VALUES_MAX" | "REMOTE_ANSWER_MAX"
  | "REMOTE_CONNECT_SEC" | "REMOTE_ID_MAX" | "WAIT_MISSING_SEC" | "FANOUT_NODE_ERROR_SEC" | "FANOUT_FETCH_SEC" | "JSON_DEPTH_MAX" | "MAX_CHARS";

/** An error of paihuo.py about a node. `body` is JSON. */
export interface NodeFault {
  readonly status: number;
  readonly body: string;
  readonly again: boolean;
  readonly words: string;
}
type Found = readonly [string, string] | NodeFault | null;
/** What a node says, or ["fault", status, error, whether another try may help]. */
export type Step = readonly [number | null, readonly [number, object] | readonly ["fault", number, string, boolean]];

/** What is JSON in them stays a text: JSON.parse() would change it. */
export interface NodeVectors {
  readonly key: string;
  readonly limits: Readonly<Record<Limit, number>> & { readonly NODE_MAY_RUN: string };
  readonly configs: readonly { readonly text: string; readonly found: string; readonly said: string }[];
  readonly sessions: Readonly<Record<string, unknown>>;
  readonly routes: readonly { readonly name: string; readonly near_target: Found; readonly near_session: Found; readonly hop_target: Found; readonly hop_session: Found }[];
  readonly answers: readonly { readonly status: number; readonly parts: Parts; readonly answer: Short; readonly fault: { readonly error: string; readonly again: boolean } | null }[];
  readonly passed: readonly { readonly status: number; readonly given: string; readonly status_now: number; readonly body: Short }[];
  readonly lists: readonly { readonly path: string; readonly status: number; readonly payload: string; readonly rows: Short; readonly state: string }[];
  readonly faults: readonly { readonly reason: string; readonly again: boolean; readonly how: string; readonly has_connected: boolean; readonly plain: NodeFault; readonly not_sure: NodeFault }[];
  readonly words: readonly { readonly error: string; readonly reason: string; readonly words: string }[];
  readonly requests: readonly { readonly name: string; readonly method: string; readonly path: string; readonly body: string | null; readonly headers: Readonly<Record<string, string>>; readonly most: number }[];
  readonly waits: readonly {
    readonly timeout: number;
    readonly steps: readonly Step[];
    /** [when, `timeout` in the question, the time for all of it, and for the connection], in seconds. */
    readonly asked: readonly (readonly [number, number, number, number])[];
    readonly told: readonly (readonly [number, string, boolean])[];
    readonly took: number;
  }[];
}

export const nodeVectors = JSON.parse(readFileSync(join(import.meta.dirname, "node_vectors.json"), "utf8")) as NodeVectors;

type Said = object | Raw | null;
/** The `body` of an answer, an answer as it is, or null for what a paihuo would say. */
export type Reply = Said | ((heard: Heard) => Promise<Said>);

export function said(status: number, body: object): Raw {
  return new Raw(status, JSON.stringify(body));
}

const ROW = { agent: "cli:stub", activity: "done", attention: "", project: "", preview: { user: "hello" }, createdAt: "2026-01-02T03:04:05Z", mine: true, kind: "cli", target: "cli:stub", result: "fine", duration_sec: 1.5, process_exit_code: 0 };
type Row = Partial<typeof ROW> & { readonly [field: string]: unknown };

/** Listens on this machine as a paihuo with one target. A script for a path comes before what it would say itself; its last reply stays. */
export class Box {
  readonly key = `k-${crypto.randomUUID()}`;
  readonly heard: Heard[] = [];
  /** What differs from a session that has ended well, by sid. */
  readonly sessions = new Map<string, Row>();
  readonly #replies = new Map<string, Reply[]>();
  readonly #server: http.Server;
  readonly #wakes = new Set<() => void>();
  port = 0;
  /** Connections that are open now. */
  open = 0;

  static async listening(t: TestContext): Promise<Box> {
    const box = new Box();
    box.port = await freePort();
    await box.listen();
    t.after(() => box.close());
    return box;
  }

  private constructor() {
    this.#server = http.createServer((request, response) => {
      const pieces: Buffer[] = [];
      request.on("data", (piece: Buffer) => pieces.push(piece)).on("error", () => undefined);
      request.on("end", () => void this.#answer(request, Buffer.concat(pieces).toString(), response));
    });
    this.#server.on("connection", (socket) => {
      this.open += 1;
      socket.on("error", () => undefined).on("close", () => (this.open -= 1));
    });
  }

  listen(): Promise<void> {
    return new Promise((resolve, reject) => void this.#server.once("error", reject).listen(this.port, "127.0.0.1", resolve));
  }

  /** Listens no more, and ends all connections. */
  close(): void {
    this.#server.close();
    this.#server.closeAllConnections();
  }

  get url(): string {
    return `http://127.0.0.1:${this.port}`;
  }

  script(path: string, ...replies: Reply[]): this {
    this.#replies.set(path, [...replies]);
    return this;
  }

  /** Changes a session, and wakes whoever waits for it. */
  change(sid: string, row: Row = {}): void {
    this.sessions.set(sid, { ...this.sessions.get(sid), ...row });
    for (const wake of this.#wakes) wake();
  }

  /** The bodies of the requests for a path, or their queries. */
  asked(path: string): Record<string, unknown>[] {
    const some = this.heard.filter((one) => one.path.split("?", 1)[0] === path);
    return some.map(({ method, path: target, body }) => (method === "POST" ? JSON.parse(body) : Object.fromEntries(new URLSearchParams(target.split("?")[1] ?? ""))) as Record<string, unknown>);
  }

  async #answer(request: http.IncomingMessage, body: string, response: http.ServerResponse): Promise<void> {
    const heard = { method: request.method ?? "", path: request.url ?? "", headers: request.headers, body };
    // Other programs of this computer may look what listens here. They are not heard.
    if (!request.headers["user-agent"]?.startsWith("paihuo/")) return void response.writeHead(404).end();
    this.heard.push(heard);
    const path = heard.path.split("?", 1)[0] ?? "";
    const left = this.#replies.get(path) ?? [null];
    const next = (left.length > 1 ? left.shift() : left[0]) ?? null;
    const found = (typeof next === "function" ? await next(heard) : next) ?? (await this.#model(path, heard));
    const { status, body: text, headers } = found instanceof Raw ? found : said(200, found);
    if (status === 0) return void response.destroy();
    const bytes = Buffer.from(text);
    response.writeHead(status, { "Content-Length": String(bytes.length), ...headers });
    // Of an answer that is shorter than it says no more comes.
    if ("Content-Length" in headers) response.write(bytes, () => response.destroy());
    else response.end(bytes);
  }

  async #model(path: string, { method, path: target, headers, body }: Heard): Promise<Said> {
    if (headers.authorization !== `Bearer ${this.key}`) return said(401, { error: "unauthorized" });
    const done = { exit_code: 0, stdout: "", stderr: "" };
    const list = (rows: object): object => ({ ...done, stdout: JSON.stringify(rows) });
    if (path === "/targets") return list({ targets: [{ id: "cli:stub", label: "stub", agent: "cli", agentKey: "cli", folder: null, tier: "standard" }] });
    const rows = [...this.sessions].map(([sid, row]) => ({ sid, ...ROW, ...row }));
    if (path === "/sessions" || path === "/pending") return list({ sessions: rows.filter((row) => path === "/sessions" || row.attention !== "") });
    if (path === "/start") {
      const sid = `cli-stub-${this.sessions.size + 1}`;
      this.change(sid);
      return { ...list({ sid }), sid };
    }
    const query = new URLSearchParams(target.split("?")[1] ?? "");
    const sid = method === "POST" ? (JSON.parse(body) as { sid?: string }).sid : query.get("sid");
    if (!this.sessions.has(sid ?? "")) return said(404, { error: "sid not found" });
    if (path === "/wait") return this.#wait(sid ?? "", Number(query.get("timeout")));
    const { result } = { ...ROW, ...this.sessions.get(sid ?? "") };
    if (path === "/show" && query.has("extract")) return { exit_code: 0, found: result !== "", result, stderr: "" };
    if (path === "/show") return list({ sid, markdown: result, items: [{ text: result }] });
    return path === "/send" ? { ...done, sid } : done;
  }

  async #wait(sid: string, seconds: number): Promise<object> {
    const now = (): typeof ROW => ({ ...ROW, ...this.sessions.get(sid) });
    const end = performance.now() + seconds * 1000;
    while (now().activity === "processing" && performance.now() < end) {
      await new Promise<void>((resolve) => {
        const late = setTimeout(done, end - performance.now()).unref(); // Whoever has asked may have left.
        const wakes = this.#wakes;
        wakes.add(done);
        function done(): void {
          clearTimeout(late);
          wakes.delete(done);
          resolve();
        }
      });
    }
    const { activity, duration_sec, process_exit_code, attention } = now();
    return { sid, activity, timed_out: activity === "processing", duration_sec, process_exit_code, ...(attention === "" ? {} : { attention }) };
  }
}

export const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };

export interface FarRunner extends Omit<Installation, "said"> {
  readonly store: Store;
  readonly far: NodeSessions;
  readonly nodes: Nodes;
  readonly parts: NodeSessionParts;
  readonly ending: AbortController;
  /** Writes nodes.json. */
  config(boxes: Boxes): void;
  /** What paihuo has said on stderr. */
  readonly told: readonly string[];
}

export interface FarOptions extends StoreParts {
  readonly registry?: object;
  readonly environment?: Readonly<Record<string, string>>;
  readonly pace?: Partial<Pace>;
}

/** What core.ts puts together, on a Store of its own. */
export async function farRunner(t: TestContext, { registry = {}, environment = {}, pace, ...storeParts }: FarOptions = {}): Promise<FarRunner> {
  let finish = async (): Promise<void> => undefined;
  t.after(() => finish()); // Before the folder goes.
  const place = installation(t, registry);
  const clock = storeParts.clock ?? systemClock;
  const { folder, say } = place;
  const store = await Store.open(place.registry, { clock, say, ...storeParts });
  const [nodes, ending] = [new Nodes(new Targets(folder, folder, say), say), endForAll()];
  const parts: NodeSessionParts = { store, nodes, queue: new Queue(), clock, folder, home: folder, environment, ownKey: null, ending: ending.signal, say, ...(pace === undefined ? {} : { pace: { ...PACE, ...pace } }) };
  const far = new NodeSessions(parts);
  finish = async () => {
    ending.abort();
    await store.end();
  };
  const config: FarRunner["config"] = (boxes) => writeNodes(folder, boxes);
  return { ...place, told: place.said, store, far, nodes, parts, ending, config };
}

/** Stand-ins by their names, or whole entries. As pairs they keep their order also if a name is a number. */
export type Boxes = Readonly<Record<string, Box | object>> | readonly (readonly [string, Box | object])[];

/** Writes nodes.json in a folder of paihuo. The key of each stand-in goes into a file of its own. */
export function writeNodes(folder: string, boxes: Boxes): void {
  const rows = (Array.isArray(boxes) ? (boxes as [string, Box | object][]) : Object.entries(boxes)).map(([name, box]) => {
    if (!(box instanceof Box)) return { name, ...box };
    writeFileSync(join(folder, `${name}.token`), `${box.key}\n`, { mode: 0o600 });
    return { name, url: box.url, token_file: `${name}.token` };
  });
  writeFileSync(join(folder, "nodes.json"), JSON.stringify(rows));
}
