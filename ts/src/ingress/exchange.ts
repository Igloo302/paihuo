/**
 * One request over HTTP and the answer to it, on a connection that nothing else will use.
 *
 * An answer may go out while the client is still sending, such as one to a wrong key. If the
 * connection were closed then, the client could lose the answer with it. So what still comes is
 * read for a moment and thrown away.
 */

import { STATUS_CODES } from "node:http";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Socket } from "node:net";
import type { Duplex } from "node:stream";

import { once } from "node:events";

import { sleep, systemClock, within } from "../os/clock.ts";
import { Room } from "../os/output.ts";
import { VERSION } from "../version.ts";
import { BODY_MAX, refuse } from "./reply.ts";
import type { Reply, Request } from "./reply.ts";

/** So often a client that has nothing more to say is written to before its answer. */
const LOOKS = 2;
/** So much of a body that is too large is read before the answer, in bytes with those of the chunks. */
export const DROP_MAX = 10_000_000;
/** What each piece counts besides. Else 10 MB in chunks of one byte take seconds, for all others too. */
const PIECE = 100;
const JSON_TYPE = "application/json; charset=utf-8";

/** The time of a client was over before all of its body was here. */
export class LateError extends Error {
  override readonly name = "LateError";
}

export interface Limits {
  /** How long a client may neither send what we wait for nor take what we send. */
  readonly silentMs: number;
  /** How long a request may take to arrive, however busy its client is. */
  readonly requestMs: number;
  /** How long a client may be silent while the rest of a body comes that nobody needs. */
  readonly dropMs: number;
  /** How long the answers under way may take at the end of paihuo. */
  readonly endMs: number;
  /** How long after the last word of a client we look whether it is still there, and then once more. */
  readonly leftMs: number;
  /** After so much silence a client that waits for a slow answer gets a sign of life. */
  readonly aliveMs: number;
}

export class Exchange implements Request {
  readonly #request: IncomingMessage;
  readonly #response: ServerResponse;
  readonly #limits: Limits;
  readonly #port: number;
  readonly #gone = new AbortController();
  /** The answer is with the system, or there is nobody to get it. */
  readonly over: Promise<void>;
  /** The head of the answer is out. */
  #hasBegun = false;
  /** All of it is. */
  #hasAnswered = false;
  #isBroken = false;
  #isLate = false;
  #endBody = (): void => undefined;

  constructor(request: IncomingMessage, response: ServerResponse, limits: Limits) {
    this.#request = request;
    this.#response = response;
    this.#limits = limits;
    const { socket } = request;
    this.#port = socket.localPort ?? 0;
    this.over = new Promise((resolve) => {
      socket.once("finish", resolve);
      socket.once("close", resolve);
    });
    response.on("close", () => {
      if (!this.#hasAnswered) this.#gone.abort(new Error("the client has gone"));
    });
    socket.setTimeout(0); // From here on it is the client that waits.
    socket.once("end", () => void this.#lookForClient());
    // With a listener Node reads the socket like any other stream. Its short cut past that would
    // never go on with a body that it has held back, once dropRest() has taken the parser away.
    socket.on("data", () => undefined);
  }

  get method(): string {
    return this.#request.method ?? "";
  }

  get target(): string {
    return this.#request.url ?? "";
  }

  get port(): number {
    return this.#port;
  }

  get gone(): AbortSignal {
    return this.#gone.signal;
  }

  header(name: string): string | null {
    // Not `headers`: of some names that has all values in one text.
    const { rawHeaders } = this.#request;
    const at = rawHeaders.findIndex((other, index) => index % 2 === 0 && other.toLowerCase() === name.toLowerCase());
    return at < 0 ? null : (rawHeaders[at + 1] ?? null);
  }

  headers(name: string): readonly string[] {
    const target = name.toLowerCase();
    const { rawHeaders } = this.#request;
    const found: string[] = [];
    for (let index = 0; index < rawHeaders.length; index += 2) {
      if ((rawHeaders[index] ?? "").toLowerCase() === target) {
        const value = rawHeaders[index + 1];
        if (value !== undefined) found.push(value);
      }
    }
    return found;
  }

  get #isChunked(): boolean {
    return this.header("Transfer-Encoding") !== null;
  }

  async body(): Promise<Buffer | null> {
    this.gone.throwIfAborted();
    if (this.#isLate) throw new LateError();
    const announced = Number(this.header("Content-Length") ?? 0);
    if (this.#isBroken) return announced > BODY_MAX ? null : Buffer.alloc(0);
    const { socket } = this.#request;
    socket.setTimeout(this.#limits.silentMs);
    const { promise, resolve, reject } = Promise.withResolvers<Buffer | null>();
    const bytes = new Room();
    let count = 0;
    let pieces = 0;
    const end = (): void => resolve(Math.max(announced, count) > BODY_MAX ? null : bytes.copy());
    this.#endBody = () => {
      if (this.#isLate) reject(new LateError());
      else if (this.#isChunked) resolve(Buffer.alloc(0));
      else end();
    };
    this.gone.addEventListener("abort", () => reject(this.gone.reason));
    this.#request.on("end", end).on("data", (piece: Buffer) => {
      count += piece.length;
      if (count <= BODY_MAX) bytes.add(piece);
      pieces += 1;
      if (socket.bytesRead + pieces * PIECE > DROP_MAX) resolve(null);
    });
    const found = await promise;
    socket.setTimeout(0);
    return found;
  }

  /** No more of the body will come, or what comes is not what the headers say, or it is too late. */
  breakOff(isLate: boolean): void {
    if (this.#request.complete) return; // It is what comes after the request.
    this.#isBroken = true;
    this.#isLate ||= isLate;
    this.#endBody();
  }

  /**
   * The client has nothing more to say. Most of them have left then, but one that waits for its
   * answer looks the same: only the second attempt to write to somebody who is not there fails. So
   * both get two times what every client of HTTP/1.1 has to skip.
   */
  async #lookForClient(): Promise<void> {
    const { socket, httpVersion } = this.#request;
    if (httpVersion !== "1.1") return; // An old one would take it for the answer.
    for (let look = 1; look <= LOOKS; look += 1) {
      await sleep(systemClock, this.#limits.leftMs);
      if (this.#hasBegun || socket.destroyed) return;
      this.#response.writeContinue();
    }
  }

  /** Sends the answer, and ends the connection as soon as the client can have it. */
  async answer(reply: Reply): Promise<void> {
    if (reply.stream !== undefined) return this.#answerStream(reply, reply.stream);
    if (reply.later !== undefined) return this.#answerSlowly(reply, reply.later);
    [this.#hasBegun, this.#hasAnswered] = [true, true];
    const { socket, complete } = this.#request;
    socket.setTimeout(this.#limits.silentMs);
    this.#response.writeHead(reply.status, headersOf(reply));
    if (complete) {
      this.#response.end(reply.text ?? undefined);
      return;
    }
    // Not end(): Node would close the connection at once.
    this.#response.flushHeaders();
    if (reply.text !== null && this.method !== "HEAD") this.#response.write(reply.text);
    leave(socket, this.#limits);
  }

  /** Writes one SSE chunk; waits for drain on backpressure, not on a slow reader disconnect. */
  async #writeStreamChunk(chunk: string, gone: AbortSignal): Promise<boolean> {
    if (gone.aborted || this.#response.destroyed) return false;
    if (this.#response.write(chunk)) return true;
    const drained = once(this.#response, "drain").then(() => true).catch(() => false);
    const left = new Promise<boolean>((resolve) => {
      if (gone.aborted || this.#response.destroyed) resolve(false);
      else {
        const onGone = (): void => resolve(false);
        gone.addEventListener("abort", onGone, { once: true });
        void drained.finally(() => gone.removeEventListener("abort", onGone));
      }
    });
    return Promise.race([drained, left]);
  }

  /** Streams chunks until the handler finishes or the client disconnects (used by SSE /events). */
  async #answerStream(reply: Reply, stream: NonNullable<Reply["stream"]>): Promise<void> {
    this.#hasBegun = true;
    this.#response.writeHead(reply.status, headersOf({ status: reply.status, headers: reply.headers, text: null }));
    this.#response.flushHeaders();
    try {
      await stream((chunk) => this.#writeStreamChunk(chunk, this.gone), this.gone);
    } finally {
      this.#hasAnswered = true;
      if (!this.#response.destroyed) this.#response.end();
    }
  }

  /** Its length is not known yet, so it goes out in pieces: if the last one is missing, the client can tell. */
  async #answerSlowly(reply: Reply, later: Promise<string>): Promise<void> {
    this.#hasBegun = true;
    this.#response.writeHead(reply.status, headersOf({ ...reply, headers: { "Content-Type": JSON_TYPE, ...reply.headers } }));
    let text: string | undefined;
    do {
      this.#response.write(" ");
      text = await within(systemClock, this.#limits.aliveMs, later).catch((error: unknown) => {
        if (!this.gone.aborted) throw error;
        return undefined; // Nobody waits for it any more.
      });
      if (this.gone.aborted) return;
    } while (text === undefined);
    this.#hasAnswered = true;
    this.#request.socket.setTimeout(this.#limits.silentMs);
    this.#response.end(text);
  }
}

/**
 * Throws away what still comes, without a look at it. Node would call us for every chunk of one
 * byte, and for every request: one client, even without the key, could keep all others waiting.
 */
export function dropRest(socket: Duplex): void {
  socket.removeAllListeners("data").on("data", () => undefined).resume();
}

/** Answers somebody whose words are no request, or none that Node would hand on. */
export function answerRaw(socket: Duplex, status: number, error: string, limits: Limits): void {
  const reply = refuse(status, error);
  const headers = Object.entries({ Date: new Date().toUTCString(), ...headersOf(reply) });
  const head = [`HTTP/1.1 ${status} ${STATUS_CODES[status]}`, ...headers.map(([name, value]) => `${name}: ${value}`)];
  socket.write(`${head.join("\r\n")}\r\n\r\n${reply.text}`);
  leave(socket as Socket, limits);
}

function headersOf({ text, headers }: Reply): Record<string, string> {
  const length = String(Buffer.byteLength(text ?? ""));
  const body = { "Content-Type": JSON_TYPE, "Content-Length": length };
  // The command of paihuo knows by Server to whom it gives the key.
  const all = { Server: `paihuo/${VERSION}`, "Cache-Control": "no-store", Connection: "close" };
  return { ...all, ...(text === null ? {} : body), ...headers };
}

/** Says that nothing more comes from us, and takes what still comes from the client for a moment. */
function leave(socket: Socket, limits: Limits): void {
  socket.end();
  dropRest(socket);
  socket.setTimeout(limits.dropMs);
  socket.on("timeout", () => socket.destroy());
  const callOff = systemClock.after(limits.silentMs, () => socket.destroy());
  socket.on("close", callOff);
}
