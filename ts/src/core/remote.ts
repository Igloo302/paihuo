/**
 * Questions to programs on other machines: which token goes with them, and what a failure means.
 *
 * The other side is not ours. It may be slow, broken or hostile, and may repeat what it was sent.
 * So a token goes only where the config says, and nobody is told of it.
 */

import type { Clock } from "../os/clock.ts";
import { errorCode, systemWords } from "../os/errors.ts";
import { NotAFileError, readStart } from "../os/files.ts";
import { HttpError } from "../os/http-client.ts";
import type { Answer, HttpFault } from "../os/http-client.ts";
import { askJson } from "../os/json-request.ts";
import type { JsonQuestion } from "../os/json-request.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { expandUser } from "../os/paths.ts";
import { pythonRepr, strip } from "../os/text.ts";
import { isHttpUrl, isThisMachine, originOf } from "../os/url.ts";
import { VERSION } from "../version.ts";
import { isSameFile } from "./folders.ts";

const PRINTABLE = /^[!-~]+$/;
/** Bytes of a token. No server takes one that is longer. */
const TOKEN_MAX = 65_536;

/**
 * "refused": the other side surely did nothing with the question. "lost": the connection broke
 * before the answer. "late": that took too long. "stopped": we have ended it. "": anything else.
 */
export type How = "refused" | "lost" | "late" | "stopped" | "";

/** Why there is no answer that can be used. */
export class RemoteError extends Error {
  override readonly name = "RemoteError";
  readonly how: How;
  /** Whether another try may help. */
  readonly again: boolean;
  /** That of an error of JSON-RPC, as it came. */
  readonly code: JsonValue;

  constructor(message: string, { how = "", again = false, code = null }: { how?: How; again?: boolean; code?: JsonValue } = {}) {
    super(message);
    this.how = how;
    this.again = again;
    this.code = code;
  }
}

/** Where a target is, and what it wants to see. At most one of the two for the token is set. */
export interface Access {
  readonly url: string;
  readonly tokenEnv: string | null;
  readonly tokenFile: string | null;
  /** Whether the token may go to another machine without TLS. */
  readonly allowHttp: boolean;
}

/** That of an entry in a config file; null if something is wrong with it. */
export function accessIn(item: JsonObject): Access | null {
  const url = item.get("url");
  const allowHttp = item.has("allow_http") ? item.get("allow_http") : false;
  const [tokenEnv, tokenFile] = [item.get("token_env") ?? null, item.get("token_file") ?? null];
  if (typeof url !== "string" || !isHttpUrl(url) || typeof allowHttp !== "boolean") return null;
  if (!isTextOrNull(tokenEnv) || !isTextOrNull(tokenFile) || (tokenEnv !== null && tokenFile !== null)) return null;
  return { url, tokenEnv, tokenFile, allowHttp };
}

function isTextOrNull(value: JsonValue): value is string | null {
  return value === null || (typeof value === "string" && strip(value) !== "");
}

/** For stderr, about an entry that has the token itself. */
export function tokenInFile(kind: string, name: string): string {
  return `${kind} ${pythonRepr(name)} is ignored: a token does not belong in the file; use token_env or token_file`;
}

/** What opens this paihuo. The core does not know it, and asks. */
export interface OwnKey {
  readonly is: (text: string) => boolean;
  /** The path of the file that has it. */
  readonly file: string;
}

export interface TokenParts {
  /** Of paihuo: a path that does not begin with "/" or "~" counts from here. */
  readonly folder: string;
  readonly home: string;
  /** The variables of paihuo. */
  readonly environment: Readonly<Record<string, string | undefined>>;
  readonly ownKey: OwnKey | null;
}

/** The token for a target, or null if it has none. RemoteError if it cannot be read, or must not go there. */
export async function tokenFor(access: Access, parts: TokenParts): Promise<string | null> {
  const path = access.tokenFile === null ? null : pathIn(parts, access.tokenFile);
  const token = await tokenIn(access, path, parts.environment);
  const to = originOf(access.url);
  if (token === null || isThisMachine(to)) return token;
  const { ownKey } = parts;
  // The file counts even if paihuo runs with the key that was in it before.
  const isOurs = ownKey !== null && (ownKey.is(token) || (path !== null && (await isSameFile(path, ownKey.file))));
  if (isOurs) throw new RemoteError("the token is the key of this paihuo, which stays here");
  if (to.protocol === "https:" || access.allowHttp) return token;
  throw new RemoteError(
    "a token does not go to another machine over plain http; use https, or set allow_http if the network itself is encrypted",
  );
}

function pathIn({ folder, home }: TokenParts, file: string): string {
  const path = expandUser(file, home);
  return path.startsWith("/") ? path : `${folder}/${path}`;
}

/** Its errors do not quote the config: somebody may have put the token itself into the wrong field. */
async function tokenIn({ tokenEnv }: Access, path: string | null, environment: TokenParts["environment"]): Promise<string | null> {
  if (tokenEnv === null && path === null) return null;
  const value = tokenEnv !== null && Object.hasOwn(environment, tokenEnv) ? environment[tokenEnv] : "";
  const token = strip(path === null ? (value ?? "") : await firstLine(path));
  const none = path === null ? "the environment variable named in token_env is not set" : "token_file is empty";
  if (token === "") throw new RemoteError(none);
  if (!PRINTABLE.test(token)) throw new RemoteError("the token has characters that cannot be sent");
  return token;
}

async function firstLine(path: string): Promise<string> {
  const problem = (words: string): RemoteError => new RemoteError(`token_file cannot be read: ${words}`);
  if (path.includes("\0")) throw problem("embedded null byte");
  const start = await readStart(path, TOKEN_MAX).catch((error: unknown) => {
    if (error instanceof NotAFileError) throw problem("it is not a file");
    if (errorCode(error) === "") throw error; // It is a mistake of ours.
    throw problem(systemWords(error));
  });
  if (start === null) throw problem("No such file or directory");
  const [line = "", ...others] = start.bytes.toString("utf8").split(/[\r\n]/, 2);
  if (start.cut && others.length === 0) throw problem("its first line is too long");
  return line;
}

/** Clean text to show or to keep: the other side may repeat what it was sent, also in JSON. */
export function withoutToken(text: string, token: string | null): string {
  return tokenCleaner(token)(text);
}

/** The same for many texts. */
export function tokenCleaner(token: string | null): (text: string) => string {
  const shapes = token === null || token === "" ? [] : [...new Set([token, JSON.stringify(token).slice(1, -1)])];
  return (text) => shapes.reduce((found, shape) => found.replaceAll(shape, "[token]"), text).toWellFormed();
}

/** How each fault of a request is called here, and whether another try may help. */
const FAULTS: Readonly<Record<HttpFault, { readonly how: How; readonly again: boolean }>> = {
  unreachable: { how: "refused", again: true },
  lost: { how: "lost", again: true },
  late: { how: "late", again: true },
  "too large": { how: "", again: false },
  stopped: { how: "stopped", again: false },
};

/** One question, whose answer may have any status. RemoteError if there is none. */
export async function askRemote(question: Omit<JsonQuestion, "from">, clock: Clock): Promise<Answer> {
  if (question.limitMs <= 0) throw new RemoteError("no answer: timed out", { how: "refused" });
  try {
    return await askJson({ ...question, from: `paihuo/${VERSION}` }, { clock });
  } catch (error) {
    throw error instanceof HttpError ? new RemoteError(error.message, FAULTS[error.why]) : error;
  }
}

/** RemoteError unless the status means that all is well. */
export function checkStatus(status: number): void {
  if (status >= 200 && status < 300) return;
  const code = `HTTP ${status}`;
  const words =
    status === 401 || status === 403 ? `auth rejected (${code})`
    : status >= 300 && status < 400 ? `redirect to another address is not followed (${code})`
    : code;
  throw new RemoteError(words, { ...meaningOf(status), how: status < 500 ? "refused" : meaningOf(status).how });
}

/** After an error with this status. But for 503, after a 5xx nobody knows how far the other side has got. */
export function meaningOf(status: number): { readonly how: How; readonly again: boolean } {
  return { how: status === 429 || status === 503 ? "refused" : "", again: status === 429 || status >= 500 };
}
