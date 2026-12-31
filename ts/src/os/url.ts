/**
 * Addresses as Python reads them: those in a config file, and what a request asks for.
 *
 * URL of Node is no help here. It repairs what is wrong, and knows neither the port 0 nor that a
 * name before an "@" may be a secret that somebody has put into the wrong place. In a request it
 * would take "/a/../health" for "/health".
 */

import { BlockList, isIP, isIPv6 } from "node:net";

import { strictText } from "./text.ts";

const PRINTABLE = /^[!-~]+$/;
/** The scheme, then a name or an address in brackets, the port, and what follows. */
const HTTP_URL = /^https?:\/\/(?:\[([^\]]*)\]|[^:/?@[\]]+)(?::([0-9]*))?(?:[/?]|$)/i;
const PORT_MAX = 65_535;
/** The scheme, the place after "//", the path and the query. */
const PARTS = /^(?:([a-z][a-z0-9+.-]*):)?(?:\/\/([^/?#]*))?([^?#]*)(?:\?([^#]*))?/is;
const PATH = /^\/[!-~]*$/;
const loopback = new BlockList();
loopback.addSubnet("127.0.0.0", 8);
loopback.addAddress("::1", "ipv6");

/** Whether paihuo takes a text for the address of a node or an agent. */
export function isHttpUrl(text: string): boolean {
  const found = PRINTABLE.test(text) && !text.includes("#") ? HTTP_URL.exec(text) : null;
  if (found === null) return false;
  const [, address, port = ""] = found;
  if (address !== undefined && !isIPv6(address)) return false;
  return port === "" || (Number(port) >= 1 && Number(port) <= PORT_MAX);
}

/** Whether a request can ask for it: a path, maybe with a query. */
export function isPath(text: string): boolean {
  return PATH.test(text);
}

/** Where a request goes. It has the fields of a URL that count for that, and no port if it is the usual one. */
export type Origin = Readonly<Pick<URL, "protocol" | "hostname" | "port" | "host">>;

/** That of an address that isHttpUrl() takes. Two are the same if all of their fields are. */
export function originOf(address: string): Origin {
  const [, name = "", digits = ""] = /^(\[[^\]]*\]|[^:]*):?([0-9]*)$/.exec(partsOf(address)?.place ?? "") ?? [];
  const protocol = /^https:/i.test(address) ? "https:" : "http:";
  const hostname = name.replace(/^[^%]*/, (all) => all.toLowerCase()); // What comes after a "%" is the name of a network.
  const usual = protocol === "https:" ? 443 : 80;
  const port = digits === "" || Number(digits) === usual ? "" : String(Number(digits));
  return { protocol, hostname, port, host: port === "" ? hostname : `${hostname}:${port}` };
}

/** Whether what is sent there surely stays on this machine. */
export function isThisMachine({ hostname }: Origin): boolean {
  // Only an address in brackets may have the name of a network behind a "%". Any other name with one belongs to somebody else.
  const host = hostname.replace(/^\[([^%\]]*).*$/, "$1");
  const family = isIP(host);
  return host === "localhost" || (family !== 0 && loopback.check(host, family === 6 ? "ipv6" : "ipv4"));
}

/** An address in its parts, as urlsplit() has them. What is not there is null. */
export interface Parts {
  readonly scheme: string | null;
  readonly place: string | null;
  readonly path: string;
  readonly query: string | null;
}

/** Null if half of a bracket is missing. What comes after a "#" is left out: no request has it. */
export function partsOf(address: string): Parts | null {
  // Spaces at the start and the ends of lines in it do not count.
  const plain = address.replace(/^[\0- ]+/, "").replace(/[\t\n\r]/g, "");
  const [, scheme, place = null, path = "", query = null] = PARTS.exec(plain) ?? [];
  if (place !== null && place.includes("[") !== place.includes("]")) return null;
  return { scheme: scheme?.toLowerCase() ?? null, place, path, query };
}

/**
 * The path and the query, as they go out, of an address in a document, which may count from that of
 * the document. Null if no request can have them. On which machine it is does not matter.
 */
export function pathFrom(document: string, address: string): string | null {
  const [from, to] = [partsOf(document), partsOf(address)];
  if (from === null || to === null) return null;
  const isWhole = Boolean(to.place) || (to.scheme !== null && to.scheme !== from.scheme);
  const path = isWhole ? to.path : to.path === "" ? from.path : resolved(from.path, to.path);
  const query = isWhole || to.path !== "" ? to.query : (to.query ?? from.query);
  const found = `${path || "/"}${query ? `?${query}` : ""}`;
  return isPath(found) ? found : null;
}

/** As urljoin() does it: without "." and "..", and one that does not begin with "/" is next to the document. */
function resolved(document: string, path: string): string {
  const folder = document.slice(0, document.lastIndexOf("/") + 1);
  const names = path.startsWith("/") ? path.split("/") : `${folder}${path}`.split("/").filter((name, at, all) => name !== "" || at === 0 || at === all.length - 1);
  const found: string[] = [];
  for (const name of names) {
    if (name === "..") found.pop();
    else if (name !== ".") found.push(name);
  }
  if ([".", ".."].includes(names.at(-1) ?? "")) found.push("");
  const joined = found.join("/");
  return joined.startsWith("/") ? joined : `/${joined}`; // A ".." too many has taken away the start.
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

/** The other way round, for a part of a path. What is in `safe` stays, as it does for quote() in Python. */
export function quote(text: string, safe = ""): string {
  const bytes = [...Buffer.from(text)].map((byte) => String.fromCharCode(byte));
  return bytes.map((char) => (/[\w.~-]/.test(char) || safe.includes(char) ? char : `%${char.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0")}`)).join("");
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
