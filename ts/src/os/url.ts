/**
 * Addresses as Python reads them: those in a config file, and what a request asks for.
 *
 * URL of Node is no help here. It repairs what is wrong, and knows neither the port 0 nor that a
 * name before an "@" may be a secret that somebody has put into the wrong place. In a request it
 * would take "/a/../health" for "/health".
 */

import { isIPv6 } from "node:net";

import { strictText } from "./text.ts";

const PRINTABLE = /^[!-~]+$/;
/** The scheme, then a name or an address in brackets, the port, and what follows. */
const HTTP_URL = /^https?:\/\/(?:\[([^\]]*)\]|[^:/?@[\]]+)(?::([0-9]*))?(?:[/?]|$)/i;
const PORT_MAX = 65_535;

/** Whether paihuo takes a text for the address of a node or an agent. */
export function isHttpUrl(text: string): boolean {
  const found = PRINTABLE.test(text) && !text.includes("#") ? HTTP_URL.exec(text) : null;
  if (found === null) return false;
  const [, address, port = ""] = found;
  if (address !== undefined && !isIPv6(address)) return false;
  return port === "" || (Number(port) >= 1 && Number(port) <= PORT_MAX);
}

/**
 * The path and the query of what a request asks for: "/show?sid=x", or a whole address as a proxy
 * may send it. Nothing in them is decoded yet. As with urlparse(), what comes after a ";" in the
 * last part of the path is no part of it.
 */
export function splitTarget(target: string): { readonly path: string; readonly query: string } {
  // Two slashes at the start do not begin the name of a host.
  const plain = target.startsWith("//") ? target.replace(/^\/+/, "/") : target;
  const local = plain.replace(/^[a-z][a-z0-9+.-]*:(?:\/\/[^/?#]*)?/i, "");
  const [whole = ""] = local.split("#", 1);
  const [path = ""] = whole.split("?", 1);
  const semicolon = path.indexOf(";", path.lastIndexOf("/") + 1);
  return { path: semicolon < 0 ? path : path.slice(0, semicolon), query: whole.slice(path.length + 1) };
}

/**
 * The fields of a query with all their values, as parse_qs() gives them. An empty one is left out,
 * unless somebody wants to know of it: then "x" is the same as "x=".
 */
export function queryFields(query: string, keepEmpty = false): ReadonlyMap<string, readonly string[]> {
  const found = new Map<string, string[]>();
  const word = (text: string): string => unquote(text.replaceAll("+", " "));
  for (const pair of query.split("&")) {
    const at = pair.indexOf("=");
    const equals = at < 0 ? pair.length : at;
    if (pair === "" || (!keepEmpty && equals >= pair.length - 1)) continue;
    const name = word(pair.slice(0, equals));
    const values = found.get(name) ?? [];
    values.push(word(pair.slice(equals + 1)));
    found.set(name, values);
  }
  return found;
}

/** With the characters that "%E6%B4%BE" stands for. What is no UTF-8 becomes U+FFFD, and "%zz" stays. */
export function unquote(text: string): string {
  return unquoted(text, (bytes) => bytes.toString("utf8"));
}

function unquoted(text: string, decode: (bytes: Buffer) => string): string {
  if (!text.includes("%")) return text;
  const bytesOf = (run: string): string =>
    run.replace(/%([0-9a-f]{2})/gi, (_, hex: string) => String.fromCharCode(Number.parseInt(hex, 16)));
  return text.replace(/[\0-\x7f]+/g, (run) => decode(Buffer.from(bytesOf(run), "latin1")));
}

/**
 * The path that a file: address of this machine stands for, as urlsplit() and unquote() find it.
 * Null if it is none, if there is more in it than a path, or if that is no UTF-8.
 */
export function pathOfFile(address: string): string | null {
  // Both spaces at the start and the ends of lines in it do not count.
  const plain = address.replace(/^[\0- ]+/, "").replace(/[\t\n\r]/g, "");
  const [, rest = null] = /^file:(.*)$/is.exec(plain) ?? [];
  if (rest === null) return null;
  const [, host = "", path = "", more = ""] = /^(?:\/\/([^/?#]*))?([^?#]*)(.*)$/s.exec(rest) ?? [];
  if ((host !== "" && host !== "localhost") || !/^\??#?$/.test(more)) return null;
  let isText = true;
  const found = unquoted(path, (bytes) => {
    const text = strictText(bytes);
    isText &&= text !== null;
    return text ?? "";
  });
  return isText ? found : null;
}
