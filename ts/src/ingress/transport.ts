/**
 * Explicit boundary between a concrete transport (loopback HTTP, in-memory, or a future relay)
 * and the route handler in front of Core.
 *
 * Authentication turns a Request into a Caller without leaking raw headers or tokens into Core.
 * Proxy-supplied identity (Caller.name) is opt-in and off by default: without an explicit
 * trustedProxy resolver, forwarded/proxy headers are never read or trusted.
 */

import type { Caller } from "../core/core.ts";
import { firstCharacters, strip } from "../os/text.ts";
import type { Key } from "./admit.ts";
import type { Handler, Request } from "./reply.ts";

export type { Caller } from "../core/core.ts";
export type { Handler, Reply, Request } from "./reply.ts";

/** Only its presence counts. */
const HOP_HEADER = "X-Paihuo-Hop";
/** Maximum characters kept for a proxy-supplied Caller.name. */
export const CALLER_NAME_MAX = 128;
/** Control, format/Bidi, lone-surrogate characters, and Unicode line/paragraph separators. */
const UNSAFE_NAME_CHARS = /[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029]/gu;
/** Credential headers that must never be reused as a trusted-proxy caller identity. */
const BLOCKED_IDENTITY_HEADERS: ReadonlySet<string> = new Set(["authorization", "proxy-authorization", "cookie"]);

/** Result of authenticating a request at the ingress boundary. */
export type AuthDecision =
  | { readonly allowed: true; readonly caller: Caller }
  | {
      readonly allowed: false;
      readonly status?: number;
      readonly error?: string;
      readonly headers?: Readonly<Record<string, string>>;
    };

/** Pluggable request authenticator (single-key bearer today, multi-key/inbox scopes later). */
export interface Authenticator {
  authenticate(request: Request, path: string): AuthDecision;
}

/**
 * Opt-in identity resolver for requests arriving through a proxy trusted by the operator.
 * Off by default (`null` / omitted): proxy headers are ignored unless explicitly configured.
 */
export type CallerIdentity =
  | { readonly header: string }
  | ((request: Request) => string | null | undefined);

export interface KeyAuthOptions {
  /** Opt-in trusted-proxy identity resolver. Defaults to null (disabled). */
  readonly trustedProxy?: CallerIdentity | null;
}

/** A running ingress that delivers requests to a Handler and drains cleanly on shutdown. */
export interface Ingress {
  /** Stops accepting new requests; in-flight requests continue. */
  close(): void;
  /** Closes and waits for in-flight replies to finish. */
  end(): Promise<void>;
}

/** Binds a Handler to a concrete transport (loopback HTTP, in-memory, or a future relay). */
export interface Transport<T extends Ingress = Ingress> {
  start(handler: Handler): Promise<T>;
}

/** Sanitizes an opt-in proxy-supplied caller name: single-line, no control chars, trimmed, capped. */
export function sanitizeCallerName(raw: string | null | undefined): string | undefined {
  if (raw === null || raw === undefined) return undefined;
  const cleaned = strip(raw.replace(UNSAFE_NAME_CHARS, ""));
  if (cleaned === "") return undefined;
  const capped = strip(firstCharacters(cleaned, CALLER_NAME_MAX));
  return capped === "" ? undefined : capped;
}

/** Resolves Caller.name only when an explicit trustedProxy resolver is configured. */
export function resolveCallerName(
  request: Request,
  trustedProxy: CallerIdentity | null | undefined = null,
): string | undefined {
  if (trustedProxy === null || trustedProxy === undefined) return undefined;
  if (typeof trustedProxy === "function") return sanitizeCallerName(trustedProxy(request));
  const headerName = strip(trustedProxy.header);
  if (headerName === "" || BLOCKED_IDENTITY_HEADERS.has(headerName.toLowerCase())) return undefined;
  let raw: string | null;
  if (request.headers !== undefined) {
    const values = request.headers(headerName);
    if (values.length !== 1) return undefined;
    raw = values[0] ?? null;
  } else {
    raw = request.header(headerName);
  }
  if (raw === null || raw.includes(",")) return undefined;
  return sanitizeCallerName(raw);
}

/** What the Core has to know about somebody who has been authenticated. */
export function callerOf(request: Request, trustedProxy: CallerIdentity | null | undefined = null): Caller {
  const hop = request.header(HOP_HEADER) !== null;
  const name = resolveCallerName(request, trustedProxy);
  return name === undefined ? { hop, may: "all", gone: request.gone } : { hop, may: "all", name, gone: request.gone };
}

/** Standard single-key Bearer authenticator with default-off trusted-proxy identity resolution. */
export function keyAuthenticator(key: Key, options: KeyAuthOptions = {}): Authenticator {
  const trustedProxy = options.trustedProxy ?? null;
  return {
    authenticate(request) {
      if (!key.opens(request.header("Authorization"))) {
        return {
          allowed: false,
          status: 401,
          error: "unauthorized",
          headers: { "WWW-Authenticate": "Bearer" },
        };
      }
      return { allowed: true, caller: callerOf(request, trustedProxy) };
    },
  };
}
