/**
 * One request to a node or an A2A agent, and its answer.
 *
 * The time is for all of it, and so are the limits of size: the other side may be slow, broken or
 * hostile. It follows no redirect and uses no proxy, because a request may carry a key. An error
 * says whether the request may have reached the other side, because a task that may be running
 * must not be started again. There is no reading of event streams: paihuo.py has none either.
 */

import { lookup as lookupName } from "node:dns/promises";
import { readFile } from "node:fs/promises";
import { request, validateHeaderName, validateHeaderValue } from "node:http";
import type { IncomingMessage } from "node:http";
import { connect, isIP } from "node:net";
import type { Socket } from "node:net";
import * as tls from "node:tls";

import { systemClock } from "./clock.ts";
import type { Clock } from "./clock.ts";
import { errorCode, systemWords } from "./errors.ts";
import { Room } from "./output.ts";
import { isPath } from "./url.ts";
import type { Origin } from "./url.ts";

export const CONNECT_MS = 10_000;
const HEADERS_MAX = 65_536;

/**
 * What has to be in the environment when Node is started for paihuo.
 *
 * Node looks up only two names at a time, unless it has more threads. One whose machine is off
 * keeps its thread for many seconds, also after we have given up. With two of them no other node
 * could be reached by its name. From inside it can be too late: loading a program may need the
 * threads already.
 */
export const NODE_NEEDS = { UV_THREADPOOL_SIZE: "32" } as const;

export interface Question {
  /** Only the scheme, the host and the port of it count. */
  readonly to: Origin;
  readonly method: "GET" | "POST";
  /** Path and query, as they go out. */
  readonly path: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly body?: Uint8Array;
  /** For everything together, the connection included. */
  readonly limitMs: number;
  /** For the connection; by default 10 seconds. */
  readonly connectMs?: number;
  /** The largest body of an answer, in bytes. */
  readonly most: number;
  /** Ends it at any moment. */
  readonly signal?: AbortSignal;
}

export interface Answer {
  readonly status: number;
  readonly body: Buffer;
}

/**
 * "no": there was no connection, so nothing went out. "perhaps": the request went out, or a part
 * of it, and no answer had begun. "yes": an answer had begun.
 */
export type Reached = "no" | "perhaps" | "yes";

/**
 * "unreachable": no connection. "late": the time is up. "lost": the connection broke, or what
 * came is not HTTP. "stopped": by the signal.
 */
export type HttpFault = "unreachable" | "late" | "lost" | "too large" | "stopped";

export class HttpError extends Error {
  override readonly name = "HttpError";
  readonly why: HttpFault;
  readonly reached: Reached;

  constructor(why: HttpFault, reached: Reached, message: string) {
    super(message);
    this.why = why;
    this.reached = reached;
  }
}

type Lookup = (host: string) => Promise<readonly { readonly address: string }[]>;

/** For tests: another clock, or names with other addresses. */
export interface Surroundings {
  readonly clock?: Clock;
  readonly lookup?: Lookup;
}

/** An end that we have made ourselves, with its reason. */
class Cut extends Error {
  readonly why: HttpFault;

  constructor(why: HttpFault, message: string) {
    super(message);
    this.why = why;
  }
}

/** What every step of a request needs to know: when it is over, whatever happens. */
interface Course {
  readonly question: Question;
  readonly clock: Clock;
  readonly cut: AbortSignal;
}

/** The answer to a request, whatever its status. HttpError if there is none. */
export async function ask(question: Question, by: Surroundings = {}): Promise<Answer> {
  const { clock = systemClock, lookup = allAddresses } = by;
  check(question);
  const end = new AbortController();
  const cancel = clock.after(question.limitMs, () => end.abort(late()));
  const stop = (): void => end.abort(new Cut("stopped", "stopped"));
  question.signal?.addEventListener("abort", stop, { once: true });
  if (question.signal?.aborted) stop();
  else if (question.limitMs <= 0) end.abort(late());
  const course = { question, clock, cut: end.signal };
  let reached: Reached = "no";
  let socket: Socket | null = null;
  try {
    socket = await connected(course, lookup);
    reached = "perhaps";
    return await exchange(course, socket, () => (reached = "yes"));
  } catch (error) {
    throw told(error, reached);
  } finally {
    cancel();
    question.signal?.removeEventListener("abort", stop);
    socket?.destroy(); // One connection for one request.
  }
}

function late(): Cut {
  return new Cut("late", "timed out");
}

/** A request that would not be one, or be two, is a mistake of ours: it must not even connect. */
function check({ to, path, headers = {} }: Question): void {
  if (!["http:", "https:"].includes(to.protocol)) throw new TypeError("not an http address");
  if (!isPath(path)) throw new TypeError("not a path for a request");
  for (const [name, value] of Object.entries(headers)) {
    validateHeaderName(name);
    validateHeaderValue(name, value);
  }
}

/** Looks up a name only once at a time, or a node that is off would keep more and more threads. */
export function oncePerName(lookup: Lookup): Lookup {
  const running = new Map<string, ReturnType<Lookup>>();
  return (host) => {
    const found = running.get(host) ?? lookup(host).finally(() => running.delete(host));
    running.set(host, found);
    return found;
  };
}

const allAddresses = oncePerName((host) => lookupName(host, { all: true, order: "verbatim" }));

/** A connection to the other side, with its certificate checked if it is https. */
async function connected(course: Course, lookup: Lookup): Promise<Socket> {
  const { question, cut } = course;
  const { to } = question;
  const host = to.hostname.replace(/^\[(.*)\]$/, "$1");
  const secure = to.protocol === "https:";
  const port = Number(to.port) || (secure ? 443 : 80);
  const limit = Math.min(question.limitMs, question.connectMs ?? CONNECT_MS);
  cut.throwIfAborted();
  const places = await inTime(course, limit, lookup(host));
  // Each address of the name gets its share: Node would give up a far machine after 250 ms, and
  // with all of the time for the first one, a second that answers would never be asked.
  const share = limit / places.length;
  let last: unknown = new Cut("unreachable", "the name has no address");
  for (const { address } of places) {
    const socket = connect({ host: address, port, noDelay: true });
    try {
      return await inTime(course, share, secure ? secured(socket, host) : ready(socket, "connect"));
    } catch (error) {
      socket.destroy();
      cut.throwIfAborted();
      last = error;
    }
  }
  throw last;
}

/** The same connection with TLS, once the other side has shown a certificate for this name. */
async function secured(socket: Socket, host: string): Promise<Socket> {
  await ready(socket, "connect");
  const servername = isIP(host) ? "" : host;
  // Said here, because NODE_TLS_REJECT_UNAUTHORIZED=0 would switch it off for the whole program.
  const safe = tls.connect({ ...(await trusted()), socket, host, servername, rejectUnauthorized: true });
  return ready(safe, "secureConnect");
}

/** SSL_CERT_FILE takes the place of the list that Node brings along, as it does in Python. */
async function trusted(): Promise<{ readonly ca?: Buffer }> {
  const file = process.env["SSL_CERT_FILE"];
  if (!file) return {};
  try {
    return { ca: await readFile(file) };
  } catch (error) {
    throw new Cut("unreachable", `SSL_CERT_FILE cannot be read: ${systemWords(error)}`);
  }
}

/** The socket, as soon as it can be used. */
function ready(socket: Socket, event: "connect" | "secureConnect"): Promise<Socket> {
  return new Promise((resolve, reject) => {
    socket.once(event, () => resolve(socket));
    socket.once("close", () => reject(new Cut("unreachable", "the connection was closed")));
    // It stays: an error that nobody listens to would end the program, however late it comes.
    socket.on("error", reject);
  });
}

/** What a promise gives, unless `ms` are over before that, or the whole request is. */
async function inTime<T>({ clock, cut }: Course, ms: number, promise: Promise<T>): Promise<T> {
  const over = Promise.withResolvers<never>();
  const cancel = clock.after(ms, () => over.reject(late()));
  const stop = (): void => over.reject(cut.reason);
  cut.addEventListener("abort", stop, { once: true });
  if (cut.aborted) stop();
  try {
    return await Promise.race([promise, over.promise]);
  } finally {
    cancel();
    cut.removeEventListener("abort", stop);
  }
}

function exchange(course: Course, socket: Socket, begun: () => void): Promise<Answer> {
  const { to, method, path, body, most, limitMs, headers: own } = course.question;
  const length = body === undefined && method === "GET" ? {} : { "Content-Length": String(body?.length ?? 0) };
  const headers = { ...own, Host: to.host, "Accept-Encoding": "identity", Connection: "close", ...length };
  // Like Python, it takes lines that end with "\n" only and other small faults. They are dangerous
  // where a second answer could follow in the same connection, and here there is none.
  const parser = { insecureHTTPParser: true, maxHeaderSize: HEADERS_MAX };
  const answer = new Promise<Answer>((resolve, reject) => {
    const outgoing = request({ createConnection: () => socket, method, path, headers, ...parser });
    let incoming: IncomingMessage | null = null;
    outgoing.on("error", (error) => {
      // Some servers send more than they have announced. That is no reason to drop the answer.
      if (!incoming?.complete) reject(error);
    });
    outgoing.on("close", () => {
      if (incoming === null) reject(new Cut("lost", "the connection was closed"));
    });
    outgoing.on("response", (message) => {
      incoming = message;
      begun();
      bodyOf(message, most).then((bytes) => resolve({ status: message.statusCode ?? 0, body: bytes }), reject);
    });
    outgoing.end(body);
  });
  return inTime(course, limitMs, answer);
}

function bodyOf(message: IncomingMessage, most: number): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const body = new Room();
    message.on("data", (piece: Buffer) => {
      if (body.length + piece.length > most) reject(new Cut("too large", `the answer is larger than ${most} bytes`));
      else body.add(piece);
    });
    message.on("end", () => resolve(body.copy()));
    const cutOff = (): void => reject(new Cut("lost", "the answer is cut off"));
    message.on("error", cutOff).on("close", cutOff); // After the end it changes nothing.
  });
}

/** The error for the caller, in the words of paihuo.py. */
function told(error: unknown, reached: Reached): HttpError {
  const why = error instanceof Cut ? error.why : "lost";
  const reason = reasonOf(error);
  if (why === "stopped") return new HttpError(why, reached, reason);
  if (reached === "no") return new HttpError("unreachable", reached, `cannot connect: ${reason}`);
  if (why === "too large") return new HttpError(why, reached, reason);
  return new HttpError(why, reached, `no answer: ${reason}`);
}

/** Why it failed. Never the words of the other side, which may say anything. */
function reasonOf(error: unknown): string {
  const code = errorCode(error);
  if (code.startsWith("HPE_")) return "broken HTTP";
  if (code === "ERR_TLS_CERT_ALTNAME_INVALID") return "the certificate is not valid for this name";
  // An error of the TLS library also has the names of its files and functions in its message.
  if (error instanceof Error && "library" in error && "reason" in error) return `TLS: ${error.reason}`;
  const [words = ""] = systemWords(error).split("; if the root CA", 1); // What follows is advice for programmers.
  return words === "socket hang up" ? "Remote end closed connection without response" : words;
}
