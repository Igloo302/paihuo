/** What the tests of a2a: targets need: their vectors, and a stand-in for an agent. */

import { readFileSync, writeFileSync } from "node:fs";
import * as http from "node:http";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { A2a } from "../src/core/a2a.ts";
import type { A2aParts } from "../src/core/a2a.ts";
import { PACE } from "../src/core/a2a-agent.ts";
import type { Pace } from "../src/core/a2a-agent.ts";
import type { A2aTurn } from "../src/core/a2a-turn.ts";
import { Logs } from "../src/core/logs.ts";
import { Places, endAllIn } from "../src/core/places.ts";
import { Store } from "../src/core/store.ts";
import type { StoreParts } from "../src/core/store.ts";
import { Targets } from "../src/core/targets.ts";
import { systemClock } from "../src/os/clock.ts";
import type { JsonValue } from "../src/os/json.ts";
import { Queue } from "../src/os/queue.ts";
import { plain } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import type { Installation } from "./core-help.ts";
import { until } from "./help.ts";
import type { Short } from "./help.ts";
import { freePort } from "./http-help.ts";

type Limit =
  | "REMOTE_TURN_SEC" | "REMOTE_MAX_CONCURRENT" | "REMOTE_DISCOVER_SEC" | "REMOTE_CONNECT_SEC" | "REMOTE_CALL_SEC" | "REMOTE_SETTLE_SEC" | "REMOTE_CANCEL_SEC"
  | "REMOTE_POLL_SEC" | "REMOTE_POLL_MAX_SEC" | "REMOTE_RETRIES" | "REMOTE_CARD_MAX" | "REMOTE_ANSWER_MAX" | "REMOTE_ID_MAX" | "REMOTE_FIELD_MAX" | "REMOTE_HISTORY"
  | "ACP_TURN_MAX" | "A2A_REASON_MAX";

/** Why there is no result. `code` is JSON. */
interface NoResult {
  readonly error: string;
  readonly code: string;
  readonly again: boolean;
  readonly how: string;
}

/** What is JSON in them stays a text: JSON.parse() would change it. */
export interface A2aVectors {
  readonly limits: Readonly<Record<Limit, number>>;
  readonly words: { readonly states: readonly string[]; readonly ends: readonly string[]; readonly codes: Readonly<Record<string, number>>; readonly not_sure: string };
  readonly places: readonly { readonly url: string; readonly paths: readonly string[]; readonly said: string; readonly origin: readonly [string, string, number] }[];
  readonly hosts: readonly { readonly host: string; readonly near: boolean }[];
  readonly card_url: string;
  readonly cards: readonly {
    readonly card: string;
    readonly chosen: { readonly path: Short; readonly version: Short; readonly tenant: Short } | null;
    readonly error: string | null;
  }[];
  readonly answers: readonly {
    readonly result: string;
    readonly error?: string;
    readonly task?: boolean;
    readonly state?: string;
    readonly note?: string;
    readonly output?: string;
    readonly text?: string;
    readonly failure?: string | null;
  }[];
  /** "$ID" stands for the id of the request. Half a character is a byte that is no UTF-8. */
  readonly replies: readonly { readonly status: number; readonly text: string; readonly result: string | null; readonly fault: NoResult | null }[];
  readonly tokens: readonly { readonly token: string | null; readonly text: string; readonly clean: string }[];
  readonly requests: readonly {
    readonly remote: { readonly version: string; readonly tenant: string; readonly context: string; readonly task: string };
    readonly words: string;
    /** The message, a question for the task and the end of it. */
    readonly asked: readonly string[];
    /** The question for tasks whose ids nobody knows. */
    readonly found: string | null;
  }[];
}

export const A2A_VECTORS_FILE = join(import.meta.dirname, "a2a_vectors.json");
export const a2aVectors = JSON.parse(readFileSync(A2A_VECTORS_FILE, "utf8")) as A2aVectors;

/** An HTTP answer as it is. Status 0 closes the connection without one. */
export class Raw {
  readonly status: number;
  readonly body: string | Buffer;
  readonly headers: Readonly<Record<string, string>>;

  constructor(status = 0, body: string | Buffer = "", headers: Readonly<Record<string, string>> = {}) {
    this.status = status;
    this.body = body;
    this.headers = headers;
  }
}

/** An answer with an error of JSON-RPC. */
export class Fault {
  readonly error: { readonly code: unknown; readonly message: unknown };
  readonly status: number;

  constructor(code: unknown, message: unknown = "no", status = 200) {
    this.error = { code, message };
    this.status = status;
  }
}

type Params = Readonly<Record<string, unknown>>;
/** The `result` of an answer, one with an error, or an answer as it is. */
type Said = object | null | Raw | Fault;
export type Reply = Said | ((params: Params, far: Far) => Promise<Said>);

export interface Heard {
  readonly method: string;
  readonly path: string;
  readonly headers: http.IncomingHttpHeaders;
  readonly body: string;
}

const NEVER = new Promise<never>(() => undefined);
/** Holds a request until the test is over, or the other side leaves. */
export const holds = async (): Promise<never> => NEVER;

/** A task as an agent of 1.0 or 0.3 tells of it. Each of `outputs` is an artifact. */
export function task(state: string, { note, outputs = [], old = false, ...more }: { note?: string; outputs?: readonly unknown[]; old?: boolean; [field: string]: unknown } = {}): object {
  const name = old ? state : `TASK_STATE_${state.toUpperCase().replaceAll("-", "_")}`;
  const parts = (words: unknown): unknown[] => (Array.isArray(words) ? words : [old ? { kind: "text", text: words } : { text: words }]);
  const status = { state: name, ...(note === undefined ? {} : { message: message(note, old) }) };
  const artifacts = outputs.length === 0 ? {} : { artifacts: outputs.map((words, n) => ({ artifactId: String(n), parts: parts(words) })) };
  return { id: "task-1", ...(old ? { kind: "task" } : {}), status, ...artifacts, ...more };
}

export function message(words: string, old = false): object {
  return { messageId: "r1", role: old ? "agent" : "ROLE_AGENT", parts: [old ? { kind: "text", text: words } : { text: words }], ...(old ? { kind: "message" } : {}) };
}

/** Listens on this machine, and answers paihuo from a script: a list for each method, whose last reply stays. */
export class Far {
  readonly heard: Heard[] = [];
  /** By path. A path that is not here is 404. */
  cards = new Map<string, Reply>();
  readonly old: boolean;
  readonly #replies = new Map<string, Reply[]>();
  readonly #server: http.Server;
  port = 0;
  /** Connections that are open now. */
  open = 0;

  static async listening(t: TestContext, { version = "1.0", port }: { version?: string; port?: number } = {}): Promise<Far> {
    const far = new Far(version === "0.3");
    // Not one that the system chooses: after close(), a connection of somebody else could get it.
    far.port = port ?? (await freePort());
    await new Promise<void>((resolve, reject) => far.#server.once("error", reject).listen(far.port, "127.0.0.1", resolve));
    t.after(() => far.close());
    const [path, url] = ["/.well-known/agent-card.json", "/rpc"];
    const interfaces = { supportedInterfaces: [{ url, protocolBinding: "JSONRPC", protocolVersion: version }] };
    far.cards.set(path, far.old ? { name: "far", url, protocolVersion: "0.3.0" } : { name: "far", ...interfaces });
    return far;
  }

  private constructor(old: boolean) {
    this.old = old;
    this.#server = http.createServer((request, response) => {
      const pieces: Buffer[] = [];
      request.on("data", (piece: Buffer) => pieces.push(piece));
      request.on("error", () => undefined);
      request.on("end", () => void this.#answer(request, Buffer.concat(pieces).toString(), response));
    });
    this.#server.on("connection", (socket) => {
      this.open += 1;
      socket.on("error", () => undefined).on("close", () => (this.open -= 1));
    });
  }

  get url(): string {
    return `http://127.0.0.1:${this.port}/`;
  }

  /** Listens no more, and ends all connections. */
  close(): void {
    this.#server.close();
    this.#server.closeAllConnections();
  }

  /** What it answers to a method, by its name in 1.0. */
  script(method: "SendMessage" | "GetTask" | "CancelTask" | "ListTasks", ...replies: Reply[]): this {
    const old = { SendMessage: "message/send", GetTask: "tasks/get", CancelTask: "tasks/cancel", ListTasks: "ListTasks" };
    this.#replies.set(this.old ? old[method] : method, [...replies]);
    return this;
  }

  /** The methods of all calls so far, or the params of those with this one. */
  calls(): string[];
  calls(method: string): Params[];
  calls(method?: string): string[] | Params[] {
    const calls = this.heard.filter(({ method: verb }) => verb === "POST").map(({ body }) => JSON.parse(body) as { method: string; params: Params });
    return method === undefined ? calls.map((call) => call.method) : calls.filter((call) => call.method === method).map(({ params }) => params);
  }

  /** The messages that it got. */
  messages(): Params[] {
    return this.calls(this.old ? "message/send" : "SendMessage").map((params) => params["message"] as Params);
  }

  async #answer(request: http.IncomingMessage, body: string, response: http.ServerResponse): Promise<void> {
    const [method, path] = [request.method ?? "", request.url ?? ""];
    // Other programs of this computer may look what listens here. They are not heard.
    if (!request.headers["user-agent"]?.startsWith("paihuo/")) return void response.writeHead(404).end();
    this.heard.push({ method, path, headers: request.headers, body });
    const { status, body: text, headers } = method === "GET" ? await this.#card(path) : await this.#reply(body);
    if (status === 0) return void response.destroy();
    const bytes = Buffer.from(text);
    response.writeHead(status, { "Content-Length": String(bytes.length), ...headers }).end(bytes);
  }

  async #card(path: string): Promise<Raw> {
    const card = this.cards.get(path) ?? new Raw(404, "no such page");
    const found = typeof card === "function" ? await card({}, this) : card;
    return found instanceof Raw ? found : new Raw(200, JSON.stringify(found));
  }

  async #reply(body: string): Promise<Raw> {
    const { id, method, params } = JSON.parse(body) as { id: unknown; method: string; params: Params };
    const left = this.#replies.get(method) ?? [new Fault(-32601, "Method not found")];
    const next = (left.length > 1 ? left.shift() : left[0]) ?? null;
    const said = typeof next === "function" ? await next(params, this) : next;
    if (said instanceof Raw) return said;
    if (said instanceof Fault) return new Raw(said.status, JSON.stringify({ jsonrpc: "2.0", id, error: said.error }));
    const isSend = method === "SendMessage" || method === "message/send";
    const result = isSend && said !== null ? this.#sent(params, said) : said;
    return new Raw(200, JSON.stringify({ jsonrpc: "2.0", id, result }));
  }

  /** As agents answer a message: in its context, and 1.0 has a name for what it is. */
  #sent(params: Params, said: object): object {
    const { contextId = "ctx-of-agent" } = params["message"] as { contextId?: string };
    const answer = { contextId, ...said };
    return this.old ? answer : { ["id" in answer ? "task" : "message"]: answer };
  }
}

/** What a turn has come to: its activity, its result and its log. */
type End = readonly [JsonValue | undefined, JsonValue | undefined, string];

export interface A2aRunner extends Omit<Installation, "said"> {
  readonly store: Store;
  readonly a2a: A2a;
  readonly parts: A2aParts;
  /** Writes the config: an agent that is there, with more fields, or whole entries. */
  targets(...entries: readonly (Far | readonly [Far, object] | object)[]): void;
  /** Starts a turn with the first target, or another one; it has to begin. Returns its sid. */
  start(text?: string, name?: string): Promise<string>;
  /** What becomes of it, when it is over. */
  end(sid: string): Promise<End>;
  /** Starts a turn whose message gets these answers, and says what becomes of it. */
  ends(far: Far, ...replies: Reply[]): Promise<End>;
  entry(sid: string): Record<string, unknown>;
  logOf(sid: string): string;
  /** What paihuo has said on stderr. */
  readonly told: readonly string[];
}

export interface A2aOptions extends StoreParts {
  readonly registry?: object;
  readonly environment?: Readonly<Record<string, string>>;
  readonly pace?: Partial<Pace>;
  readonly most?: number;
  readonly ownKey?: A2aParts["ownKey"];
}

/** Short pauses, for a test should not wait for nothing. The limits stay as they are. */
const QUICK = { pollMs: 5, pollMaxMs: 5, settleMs: 50 };

/** What core.ts puts together, on a Store of its own. The test ends all of it. */
export async function a2aRunner(t: TestContext, options: A2aOptions = {}): Promise<A2aRunner> {
  const { registry = {}, environment = {}, pace = {}, most = 4, ownKey = null, ...storeParts } = options;
  let finish = async (): Promise<void> => undefined;
  t.after(() => finish()); // Before the folder goes, or a last look at logs/ would bring it back.
  const place = installation(t, registry);
  const clock = storeParts.clock ?? systemClock;
  const { folder, say } = place;
  const store = await Store.open(place.registry, { clock, say, ...storeParts });
  const places = new Places<A2aTurn>({ kind: "a2a", most, clock, say });
  const parts: A2aParts = {
    ...{ store, logs: new Logs(folder), targets: new Targets(folder, folder, say), queue: new Queue(), remotes: places, clock, say },
    ...{ folder, home: folder, environment, ownKey, pace: { ...PACE, ...QUICK, ...pace } },
  };
  const a2a = new A2a(parts);
  finish = async () => {
    await endAllIn(places, "test over");
    await store.end();
  };
  const targets: A2aRunner["targets"] = (...entries) => {
    const rows = entries.map((entry) => {
      const [far, more] = entry instanceof Far ? [entry, {}] : Array.isArray(entry) ? (entry as [Far, object]) : [null, entry];
      return far === null ? more : { name: "far", url: far.url, ...more };
    });
    writeFileSync(join(folder, "a2a-targets.json"), JSON.stringify(rows));
  };
  const logOf = (sid: string): string => readFileSync(place.log(`${sid}.md`), "utf8");
  const entry = (sid: string) => plain(store.get(sid)) as Record<string, unknown>;
  const start: A2aRunner["start"] = async (text = "hello", name = "far") => {
    const { status, body } = await a2a.start({ name, text, run: null });
    if (status !== 200) throw new Error(`${name}: ${status} ${JSON.stringify(body)}`);
    return String(body["sid"]);
  };
  const end: A2aRunner["end"] = async (sid) => {
    await until(`the end of ${sid}`, () => !store.isRunning(sid), 30_000);
    await store.saved();
    return [store.get(sid)?.get("activity"), store.get(sid)?.get("result"), logOf(sid)];
  };
  const ends: A2aRunner["ends"] = async (far, ...replies) => {
    far.script("SendMessage", ...replies);
    return end(await start());
  };
  return { ...place, told: place.said, store, a2a, parts, targets, start, end, ends, entry, logOf };
}
