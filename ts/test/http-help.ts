/** What the tests of ingress/ need: its vectors, raw requests, and a server in a process of its own. */

import { spawn } from "node:child_process";
import { randomInt } from "node:crypto";
import { closeSync, copyFileSync, existsSync, mkdirSync, openSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { connect, createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { folder as newFolder, until } from "./help.ts";
import { fork } from "./quick.ts";

interface Setting<T> {
  readonly value: string | null;
  readonly found: T | null;
  /** With what words paihuo.py refuses to start. */
  readonly said: string | null;
}

/** What a wait asks for, or with what words it is refused. */
interface Waited {
  readonly asked: {
    readonly sid?: string;
    readonly sids?: readonly string[];
    readonly run?: string;
    readonly timeout: number;
    /** As paihuo.py takes it if the run is no batch. */
    readonly summary: boolean | null;
  } | null;
  readonly error: string | null;
}

export interface HttpVectors {
  readonly version: string;
  readonly limits: {
    readonly PORT: number;
    readonly BODY_MAX: number;
    readonly A2A_DROP_MAX: number;
    readonly SOCKET_TIMEOUT_SEC: number;
    readonly DROP_BODY_SEC: number;
    readonly A2A_LAST_ANSWER_SEC: number;
    readonly WAIT_DEFAULT_SEC: number;
    readonly MCP_WAIT_DEFAULT_SEC: number;
    readonly WAIT_MAX_SEC: number;
    readonly FANOUT_MAX_TASKS: number;
    readonly JSON_DEPTH_MAX: number;
  };
  readonly mcp_versions: readonly string[];
  readonly mcp_tools: readonly { readonly name: string }[];
  readonly waits: readonly (Waited & { readonly query: string })[];
  readonly wait_tools: readonly (Waited & { readonly json: string })[];
  readonly values: readonly {
    readonly tool: "earlier" | "find" | "inbox" | "tasks";
    readonly field: string;
    readonly json: string;
    /** The arguments for the command of Vibe Island. */
    readonly asked: readonly (string | number)[] | null;
    readonly error: string | null;
  }[];
  readonly too_large_for_a2a: string;
  readonly targets: readonly {
    readonly target: string;
    readonly path: string;
    readonly fields: readonly (readonly [string, readonly string[]])[];
    /** With the empty ones. */
    readonly all_fields: readonly (readonly [string, readonly string[]])[];
  }[];
  readonly keys: readonly { readonly key: string; readonly header: string | null; readonly opens: boolean }[];
  readonly pages: readonly { readonly origin: string | null; readonly host: string | null; readonly good: boolean }[];
  readonly ports: readonly Setting<number>[];
  readonly keep_days: readonly Setting<number>[];
  readonly folders: readonly Setting<readonly string[]>[];
  readonly numbers: readonly {
    readonly raw: string;
    readonly earlier: string | null;
    readonly inbox: string | null;
    readonly find: string | null;
  }[];
  readonly a2a: {
    readonly acp: unknown;
    readonly cli: unknown;
    readonly paths: readonly { readonly path: string; readonly card: boolean; readonly call: boolean }[];
  };
}

export const HTTP_VECTORS_FILE = join(import.meta.dirname, "http_vectors.json");
export const httpVectors = JSON.parse(readFileSync(HTTP_VECTORS_FILE, "utf8")) as HttpVectors;

/** An answer as it came, taken apart. */
export interface Raw {
  readonly status: number;
  /** By their names in lower case. */
  readonly headers: ReadonlyMap<string, string>;
  readonly body: string;
  /** Everything, with the head. */
  readonly all: string;
}

export interface Way {
  /** Whether the client says that nothing more comes. It still waits for the answer. */
  readonly half?: boolean;
  /** Milliseconds after which it gives up. */
  readonly ms?: number;
}

/** Sends bytes to a port on this machine, and reads until the other side closes. */
export function ask(port: number, bytes: string | Buffer, { half = false, ms = 20_000 }: Way = {}): Promise<Raw> {
  return new Promise((resolve, reject) => {
    const pieces: Buffer[] = [];
    const socket = connect({ port, host: "127.0.0.1", allowHalfOpen: true });
    const late = setTimeout(() => socket.destroy(new Error(`no end of the answer: ${Buffer.concat(pieces)}`)), ms);
    let broken: Error | null = null;
    socket.on("data", (piece) => pieces.push(piece));
    socket.on("end", () => socket.end());
    socket.on("error", (error) => (broken = error));
    socket.on("close", () => {
      clearTimeout(late);
      const answer = takenApart(Buffer.concat(pieces).toString("utf8"));
      if (broken !== null && answer.status === 0) reject(broken);
      else resolve(answer);
    });
    socket.write(typeof bytes === "string" ? Buffer.from(bytes, "latin1") : bytes);
    if (half) socket.end();
  });
}

/** Status 0 if it is no answer. */
export function takenApart(all: string): Raw {
  const end = all.indexOf("\r\n\r\n");
  const [first = "", ...lines] = all.slice(0, Math.max(0, end)).split("\r\n");
  const headers = lines.map((line): [string, string] => {
    const colon = line.indexOf(":");
    return [line.slice(0, colon).toLowerCase(), line.slice(colon + 1).trim()];
  });
  const [status, sent] = [Number(/^HTTP\/1\.[01] (\d{3})/.exec(first)?.[1] ?? 0), all.slice(end + 4)];
  const isChunked = headers.some(([name, value]) => name === "transfer-encoding" && value === "chunked");
  return { status, headers: new Map(headers), body: isChunked ? unchunked(sent) : sent, all };
}

/** What comes in pieces, each after its size in bytes. */
function unchunked(text: string): string {
  const [, size = "0"] = /^([0-9a-f]+)\r\n/.exec(text) ?? [];
  const bytes = Buffer.from(text);
  const [start, end] = [size.length + 2, size.length + 2 + Number.parseInt(size, 16)];
  return end === start ? "" : bytes.toString("utf8", start, end) + unchunked(bytes.toString("utf8", end + 2));
}

/**
 * A port for a server that starts soon. The system gives none of these to a connection in the meantime,
 * and no other test chooses it: there is a file with its number, as in free_port() of tests/harness.py.
 */
export async function freePort(): Promise<number> {
  const chosen = join(tmpdir(), "paihuo-test-ports");
  mkdirSync(chosen, { recursive: true });
  for (;;) {
    const port = randomInt(20_000, 32_000);
    if (!isOurs(join(chosen, String(port)))) continue;
    const server = createServer();
    const isFree = await new Promise<boolean>((resolve) => {
      server.on("error", () => resolve(false)).listen(port, "127.0.0.1", () => resolve(true));
    });
    if (!isFree) continue;
    await new Promise((resolve) => server.close(resolve));
    return port;
  }
}

/** Makes the file for a port. False if another test has made it in the last five minutes. */
function isOurs(path: string): boolean {
  const made = statSync(path, { throwIfNoEntry: false })?.mtimeMs;
  if (made !== undefined && Date.now() - made > 300_000) rmSync(path, { force: true });
  try {
    closeSync(openSync(path, "wx"));
    return true;
  } catch {
    return false;
  }
}

export interface Program {
  /** Everything on stdout and stderr so far. */
  said(): string;
  /** The same of stderr only. */
  complained(): string;
  /** Nobody reads that any more. */
  deafen(): void;
  kill(signal: NodeJS.Signals): void;
  /** The exit code, or the name of the signal that has ended it. */
  readonly over: Promise<number | string | null>;
}

const MAIN = join(import.meta.dirname, "../src/main.ts");
const PS_PRELOAD = join(import.meta.dirname, "ps-preload.ts");
export const ROOT = join(import.meta.dirname, "../..");

/** paihuo.py and paihuo_platform.py for an isolated server folder. */
export function copyPaihuoRuntime(folder: string): void {
  copyFileSync(join(ROOT, "paihuo.py"), join(folder, "paihuo.py"));
  copyFileSync(join(ROOT, "paihuo_platform.py"), join(folder, "paihuo_platform.py"));
}
const LISTENS = /^paihuo listening on http:\/\/127\.0\.0\.1:(\d+)$/m;

export interface Start {
  readonly folder: string;
  readonly env?: Readonly<Record<string, string>>;
  /** What comes after the name of the program; by default nothing, and `folder` is where it runs. */
  readonly args?: readonly string[];
  /** paihuo.py in the place of the new version. It looks for its files next to itself. */
  readonly old?: boolean;
  /** What starts the new version, if it is not src/main.ts. */
  readonly command?: readonly string[];
  /** A program in the place of /bin/ps. It has to be there if there is a stand-in for Vibe Island that may fail. */
  readonly ps?: string;
}

/**
 * The variables of a user who has nothing, and these. Nothing of the user's own paihuo: the bridges would look for
 * apps and browsers, and some versions of Node say on stderr that they can run TypeScript.
 */
export function variables(env: Readonly<Record<string, string>> = {}): Record<string, string> {
  const none = { HOME: "/nonexistent/home", PAIHUO_EXPERIMENTAL: "0", NODE_NO_WARNINGS: "1" };
  return { PATH: process.env["PATH"] ?? "", ...none, ...env };
}

/** Starts paihuo in a process of its own, for such a user. The test ends it. */
export function run(t: TestContext, { folder, env = {}, args = [], old = false, ps, command = [process.execPath, ...(ps === undefined ? [] : ["--import", PS_PRELOAD]), MAIN] }: Start): Program {
  if (old) return runOld(t, { folder, args, env: variables({ ...(ps === undefined ? {} : { TEST_PS: ps }), ...env }), script: ps === undefined ? "paihuo.py" : "with-ps.py" });
  // With it a start of this version takes a quarter of the processor time.
  const cache = process.env["NODE_COMPILE_CACHE"];
  const quick = cache === undefined ? {} : { NODE_COMPILE_CACHE: cache };
  const [name = "", ...words] = [...command, ...args];
  const all = variables({ ...quick, ...(ps === undefined ? {} : { TEST_PS: ps }), ...env });
  const child = spawn(name, words, { cwd: folder, env: all, stdio: ["ignore", "pipe", "pipe"] });
  let [said, complaints] = ["", ""];
  for (const stream of [child.stdout, child.stderr]) {
    stream.setEncoding("utf8").on("data", (piece: string) => {
      said += piece;
      if (stream === child.stderr) complaints += piece;
    });
  }
  const over = new Promise<number | string | null>((resolve, reject) => {
    child.on("close", (code, signal) => resolve(code ?? signal));
    child.on("error", reject);
  });
  t.after(async () => {
    child.kill("SIGKILL");
    await over;
  });
  const deafen = (): void => [child.stdout, child.stderr].forEach((stream) => stream.destroy());
  return { said: () => said, complained: () => complaints, deafen, kill: (signal) => void child.kill(signal), over };
}

/** What starts paihuo.py with the program in TEST_PS in the place of /bin/ps. */
const WITH_PS = "import os\nimport paihuo\npaihuo.PS = os.environ['TEST_PS']\npaihuo.main()\n";

/** paihuo.py, which says its words into files. */
function runOld(t: TestContext, { folder, args, env, script }: Required<Pick<Start, "folder" | "args" | "env">> & { readonly script: string }): Program {
  copyPaihuoRuntime(folder);
  if (script !== "paihuo.py") writeFileSync(join(folder, script), WITH_PS);
  const place = newFolder(t);
  const [out, err] = [join(place, "out"), join(place, "err")];
  const { pid, over } = fork({ args: [join(folder, script), ...args], cwd: folder, env, out, err });
  const read = (path: string): string => (existsSync(path) ? readFileSync(path, "utf8") : "");
  let isOver = false;
  void over.then(() => (isOver = true));
  const kill = (signal: NodeJS.Signals): void => {
    // If it has ended in the meantime, somebody else may have its number.
    void pid.then((number) => isOver || process.kill(number, signal)).catch(() => undefined);
  };
  t.after(async () => {
    kill("SIGKILL");
    await over;
  });
  return { said: () => read(out) + read(err), complained: () => read(err), deafen: () => undefined, kill, over };
}

export interface Server extends Program {
  readonly port: number;
  readonly key: string;
  /** A request with the key, unless `head` has another one. */
  ask(method: string, target: string, body?: string, head?: string): Promise<Raw>;
}

/** The same, and waits until it listens. */
export async function served(t: TestContext, start: Start): Promise<Server> {
  const port = await freePort();
  const program = run(t, { ...start, env: { PAIHUO_PORT: String(port), ...start.env } });
  let code: number | string | null = null;
  void program.over.then((end) => (code = end));
  await until("the server listens", () => LISTENS.test(program.said()) || code !== null, 30_000);
  if (code !== null) throw new Error(`it has ended with ${String(code)}: ${program.said()}`);
  const key = readFileSync(join(start.folder, "api-key.txt"), "utf8").trim();
  const asked: Server["ask"] = (method, target, body = "", head = `Authorization: Bearer ${key}\r\n`) => {
    const bytes = Buffer.from(body).toString("latin1");
    const length = `Content-Length: ${bytes.length}\r\n`;
    return ask(port, `${method} ${target} HTTP/1.1\r\nHost: 127.0.0.1\r\n${head}${length}\r\n${bytes}`);
  };
  return { ...program, port, key, ask: asked };
}
