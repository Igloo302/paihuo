/**
 * The server: it listens on this machine only, and turns bytes into requests.
 *
 * Each connection has one request, as in the Python version. What is wrong with a request before
 * anybody can say what it asks for is answered here, in JSON like everything else.
 */

import { createServer } from "node:http";
import type { IncomingMessage, Server, ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import type { Duplex } from "node:stream";

import { systemClock, within } from "../os/clock.ts";
import { StartError, errorCode, systemWords, traceOf } from "../os/errors.ts";
import { pythonRepr } from "../os/text.ts";
import { Exchange, LateError, answerRaw, dropRest } from "./exchange.ts";
import type { Limits } from "./exchange.ts";
import { refuse } from "./reply.ts";
import type { Handler, Reply } from "./reply.ts";
import type { Ingress, Transport } from "./transport.ts";

export { DROP_MAX } from "./exchange.ts";
export type { Limits } from "./exchange.ts";

export const HOST = "127.0.0.1";
export const LIMITS: Limits = { silentMs: 30_000, requestMs: 300_000, dropMs: 2000, endMs: 2000, leftMs: 500, aliveMs: 2000 };
/** Of the first line and of that of each header, and of all of them together, in bytes. */
const LINE_MAX = 65_536;
const HEAD_MAX = 200_000;
const HEADERS_MAX = 99;
/** How often Node looks for requests that take too long. */
const LOOK_MS = 30_000;
const TOO_LATE = [408, "the request took too long"] as const;

export interface Listener extends Ingress {
  readonly host: string;
  readonly port: number;
}

/** Loopback-only HTTP transport (127.0.0.1). */
export function loopbackTransport(
  port: number,
  say: (line: string) => void,
  changed: Partial<Limits> = {},
): Transport<Listener> {
  return { start: (handler) => listen(port, handler, say, changed) };
}

/** Port 0 stands for any that is free. `say` takes a line for stderr. */
export async function listen(
  port: number,
  handler: Handler,
  say: (line: string) => void,
  changed: Partial<Limits> = {},
): Promise<Listener> {
  const front = new Front(handler, say, { ...LIMITS, ...changed });
  await new Promise<void>((resolve, reject) => {
    front.server.once("error", (error) =>
      reject(new StartError(`cannot listen on ${HOST}:${port}: ${systemWords(error)}`, { cause: error })),
    );
    front.server.listen({ port, host: HOST }, resolve);
  });
  // One client that cannot be let in must not end paihuo.
  front.server.on("error", (error) => say(`cannot take a connection: ${systemWords(error)}`));
  const { address, port: own } = front.server.address() as AddressInfo;
  return { host: address, port: own, close: () => front.close(), end: () => front.end() };
}

class Front {
  readonly server: Server;
  readonly #handler: Handler;
  readonly #say: (line: string) => void;
  readonly #limits: Limits;
  readonly #open = new Set<Duplex>();
  /** The one request of each connection. */
  readonly #exchanges = new WeakMap<Duplex, Exchange>();
  readonly #refused = new WeakSet<Duplex>();
  readonly #underWay = new Map<Duplex, Exchange>();

  constructor(handler: Handler, say: (line: string) => void, limits: Limits) {
    this.#handler = handler;
    this.#say = say;
    this.#limits = limits;
    const times = { requestTimeout: limits.requestMs, connectionsCheckingInterval: Math.min(limits.requestMs, LOOK_MS) };
    // Python asks for no Host either.
    this.server = createServer({ ...times, maxHeaderSize: HEAD_MAX, requireHostHeader: false });
    this.server.timeout = limits.silentMs;
    this.server.maxHeadersCount = 0; // Else Node leaves some out without a word.
    // Else a client that has said all, and closes its half, would get no answer. Node has always
    // had this switch, but does not describe it; listen.test.ts notices if it goes away.
    Object.assign(this.server, { httpAllowHalfOpen: true });
    const take = (request: IncomingMessage, response: ServerResponse): void => {
      if (this.#exchanges.has(request.socket)) return dropRest(request.socket); // Only the first counts.
      this.#take(request, new Exchange(request, response, limits)).catch((error: unknown) => {
        this.#tell(error);
        request.socket.destroy();
      });
    };
    // close() would also end those whose answer is written but not yet with the client. We end the idle ones ourselves.
    this.server.closeIdleConnections = () => undefined;
    this.server.on("request", take).on("checkExpectation", take);
    this.server.on("connect", (request, socket) => {
      if (this.#exchanges.has(socket)) dropRest(socket);
      else this.#refuse(socket, 501, unsupported(request.method));
    });
    this.server.on("clientError", (error, socket) => this.#failed(error, socket));
    this.server.on("connection", (socket) => {
      this.#open.add(socket);
      socket.on("close", () => this.#open.delete(socket));
    });
  }

  close(): void {
    this.server.close();
    for (const socket of this.#open) if (!this.#underWay.has(socket)) socket.destroy();
  }

  async end(): Promise<void> {
    this.close();
    const answers = [...this.#underWay.values()].map((exchange) => exchange.over);
    await within(systemClock, this.#limits.endMs, Promise.all(answers));
    for (const socket of this.#open) socket.destroy();
  }

  async #take(request: IncomingMessage, exchange: Exchange): Promise<void> {
    this.#exchanges.set(request.socket, exchange);
    this.#underWay.set(request.socket, exchange);
    const reply = refusalOf(request) ?? (await this.#ask(exchange));
    if (!exchange.gone.aborted) {
      const line = `${exchange.method} ${exchange.target} HTTP/${request.httpVersion}`;
      this.#say(`${HOST} - "${line}" ${reply.status} -`);
      await exchange.answer(reply);
      await exchange.over;
    }
    this.#underWay.delete(request.socket);
  }

  /** An unexpected error is an answer too, and only stderr tells more of it. */
  async #ask(exchange: Exchange): Promise<Reply> {
    try {
      const reply = await this.#handler(exchange);
      if (reply.later === undefined) return reply;
      const text = await within(systemClock, this.#limits.aliveMs, reply.later);
      return text === undefined ? reply : { status: reply.status, headers: reply.headers, text }; // It is like any other then.
    } catch (error) {
      if (error instanceof LateError) return refuse(...TOO_LATE);
      if (error !== exchange.gone.reason) this.#tell(error);
      return refuse(500, "internal error");
    }
  }

  #tell(error: unknown): void {
    this.#say(traceOf(error));
  }

  /** Node cannot read what has come, or the connection is broken. */
  #failed(error: Error, socket: Duplex): void {
    const isLate = errorCode(error) === "ERR_HTTP_REQUEST_TIMEOUT";
    if (!isLate && !errorCode(error).startsWith("HPE_")) return void socket.destroy();
    const exchange = this.#exchanges.get(socket);
    if (exchange !== undefined) return exchange.breakOff(isLate);
    this.#refuse(socket, ...(isLate ? TOO_LATE : faultIn(error)));
  }

  #refuse(socket: Duplex, status: number, error: string): void {
    if (this.#refused.has(socket)) return; // It goes on sending the same.
    this.#refused.add(socket);
    socket.on("error", () => undefined);
    this.#say(`${HOST} - code ${status}, message ${error}`);
    answerRaw(socket, status, error, this.#limits);
  }
}

function unsupported(method = ""): string {
  return `Unsupported method (${pythonRepr(method)})`;
}

function wrongVersion(version: string): string {
  return `Invalid HTTP version (${version})`;
}

/** What is wrong with a request that Node could read; null if it is all right. */
function refusalOf({ method, url = "", httpVersion, httpVersionMajor, rawHeaders }: IncomingMessage): Reply | null {
  if (httpVersionMajor > 1) return refuse(505, wrongVersion(httpVersion));
  // Nobody speaks HTTP/0.9 any more: the end of the line is missing.
  if (httpVersionMajor < 1) return refuse(400, "bad request: no HTTP version");
  if (`${method} ${url} HTTP/1.1\r\n`.length > LINE_MAX) return refuse(414, "the address is too long");
  // Names and values take turns. How many spaces there were nobody knows any more.
  const isLong = (text: string, at: number): boolean =>
    at % 2 === 0 && `${text}: ${rawHeaders[at + 1]}\r\n`.length > LINE_MAX;
  if (rawHeaders.some(isLong)) return refuse(431, "a header is too long");
  return rawHeaders.length / 2 > HEADERS_MAX ? refuse(431, "too many headers") : null;
}

/** The status and the words for what is no request. */
function faultIn(error: Error): readonly [number, string] {
  const { code, reason, rawPacket } = error as Error & { code?: string; reason?: unknown; rawPacket?: unknown };
  if (code === "HPE_HEADER_OVERFLOW") return [431, "the headers are too large"];
  const first = Buffer.isBuffer(rawPacket) ? rawPacket.toString("latin1", 0, LINE_MAX) : "";
  const [, method, version = ""] = /^([!-~]{1,50}) [!-~]+ HTTP\/([0-9]{1,10}\.[0-9]{1,10})\r\n/.exec(first) ?? [];
  if (Number.parseInt(version, 10) > 1) return [505, wrongVersion(version)];
  if (code === "HPE_INVALID_METHOD" && method !== undefined) return [501, unsupported(method)];
  return [400, `bad request: ${typeof reason === "string" ? reason : "it is cut off"}`];
}
