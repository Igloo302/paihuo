/**
 * Who may ask: whoever has the key. For a web page that is not enough.
 *
 * The key is in api-key.txt, readable by its owner only. It is never in an answer, in a line on
 * stderr or in an error.
 */

import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { join } from "node:path";

import type { Caller } from "../core/core.ts";
import { StartError, describeError } from "../os/errors.ts";
import { createPrivate, makePrivate, readStart } from "../os/files.ts";
import { strictText, strip } from "../os/text.ts";
import type { Request } from "./reply.ts";

const FILE = "api-key.txt";
const FILE_MAX = 65_536; // Bytes. A key that is longer does not fit into a header.
const KEY_BYTES = 32;
/** Only its presence counts. */
const HOP_HEADER = "X-Paihuo-Hop";
const LOCAL_PAGE = /^https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?$/i;

/** The path of the file with the key. */
export function keyFile(folder: string): string {
  return join(folder, FILE);
}

/** The key of this folder; a new one at the first start. The lock of the folder has to come first. */
export async function readOrCreateKey(folder: string, say: (line: string) => void): Promise<string> {
  const path = keyFile(folder);
  const fresh = randomBytes(KEY_BYTES).toString("base64url");
  if (await createPrivate(path, `${fresh}\n`)) return fresh;
  const start = await readStart(path, FILE_MAX);
  if (start === null) throw new StartError(`${FILE} is a link to a file that is not there`);
  if (start.cut) throw new StartError(`${FILE} is too large`);
  const text = strictText(start.bytes);
  if (text === null) throw new StartError(`${FILE} is not UTF-8`);
  const key = strip(text);
  if (key === "") throw new StartError(`${FILE} is empty`);
  await makePrivate(path).catch((error: unknown) => say(`cannot restrict ${FILE}: ${describeError(error)}`));
  return key;
}

export class Key {
  readonly #digest: Buffer;

  constructor(key: string) {
    this.#digest = digestOf(Buffer.from(key));
  }

  /** Whether an Authorization header has it. */
  opens(header: string | null): boolean {
    const [scheme = "", ...rest] = (header ?? "").split(" ");
    const token = strip(rest.join(" "));
    if (scheme.toLowerCase() !== "bearer" || token === "") return false;
    return this.#is(Buffer.from(token, "latin1")); // As Node gives the bytes of a header.
  }

  /** Whether a text is it, such as a token that somebody has set for another machine. */
  is(text: string): boolean {
    return this.#is(Buffer.from(text));
  }

  /** The time must not tell how much of it is right. */
  #is(bytes: Buffer): boolean {
    return timingSafeEqual(digestOf(bytes), this.#digest);
  }
}

function digestOf(bytes: Buffer): Buffer {
  return createHash("sha256").update(bytes).digest();
}

/**
 * Takes the key out of a line for stderr. Whoever puts it into an address by mistake must not find
 * it in a log, and programs encode some of its characters there, each in its own way.
 */
export function withoutKey(key: string): (line: string) => string {
  const spaced = (text: string): string => text.replaceAll("+", " "); // Either may stand for the other.
  const wanted = spaced(Buffer.from(key).toString("latin1"));
  return (line) => {
    const words = line.replaceAll(key, "[key]").match(/%[0-9a-f]{2}|[^]/gi) ?? [];
    const bytes = words.map((word) => (word.length === 3 ? String.fromCharCode(Number(`0x${word.slice(1)}`)) : word));
    const found = spaced(bytes.join("")).split(wanted);
    let at = 0;
    const kept = found.map((part) => {
      const text = words.slice(at, at + part.length).join("");
      at += part.length + wanted.length;
      return text;
    });
    return kept.join("[key]");
  };
}

/** What the Core has to know about somebody who has shown the key. */
export function callerOf(request: Request): Caller {
  return { hop: request.header(HOP_HEADER) !== null, may: "all", gone: request.gone };
}

/**
 * Whether a web page may call /mcp; without an Origin it is no web page.
 *
 * In DNS rebinding a page of http://evil.example gives that name our address, and Host and Origin
 * agree. So they count only with https: we speak plain HTTP, and the name needs a certificate at a
 * proxy that the user runs, such as Tailscale Serve, which passes on the Host of the client.
 */
export function isOwnPage(origin: string | null, host: string | null): boolean {
  if (origin === null || LOCAL_PAGE.test(origin)) return true;
  return Boolean(host) && origin.toLowerCase() === `https://${host}`.toLowerCase();
}
