/**
 * JSON as the Python version reads and writes it.
 *
 * JSON.parse() puts the keys of an object that look like numbers before all others, rounds long
 * integers, and forgets whether a number was 60 or 60.0. Here an object is a Map, in the order of
 * the text, so a run may be called "2026" or `__proto__`. An integer that a number cannot hold is
 * a bigint, and what is no integer is a Float.
 */

import { pythonRepr } from "./text.ts";

/** Of one number, as in paihuo.py: a longer one is an attack or a mistake. */
const DIGITS_MAX = 4000;
const DEPTH_MAX = 500;
const NUMBER = /^-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$/;
const WORDS = { t: ["true", true], f: ["false", false], n: ["null", null] } as const;
/** Python writes and reads them, but they are no JSON. */
const PYTHON_WORDS = ["NaN", "Infinity", "-Infinity"];

/**
 * A number that was written with a point or an exponent. paihuo.py refuses it where it needs an
 * integer, even 60.0. All of them are Floats and not only the whole ones: code that forgets them
 * then fails with the first duration, and not with one in ten.
 */
export class Float {
  readonly value: number;

  constructor(value: number) {
    this.value = value;
  }
}

export type JsonObject = ReadonlyMap<string, JsonValue>;
/** A number or bigint in it is always an integer. */
export type JsonValue = null | boolean | number | bigint | Float | string | readonly JsonValue[] | JsonObject;
/** What can be written: also a plain object. A field that is undefined is left out. */
export type Writable =
  | JsonValue
  | readonly Writable[]
  | ReadonlyMap<string, Writable>
  | { readonly [key: string]: Writable | undefined };

/** Why a text is no JSON, and where. It does not quote the text, which may hold a token. */
export class JsonError extends Error {
  override readonly name = "JsonError";
}

export function isJsonObject(value: JsonValue | undefined): value is JsonObject {
  return value instanceof Map;
}

export function isJsonList(value: JsonValue | undefined): value is readonly JsonValue[] {
  return Array.isArray(value);
}

/** Thrown where nobody asks why: to make an error with its stack takes ten times as long as to read a short line. */
const NO_JSON = new JsonError("no JSON");
/** The same for a text that may well be JSON. */
const TOO_DEEP = new JsonError("nested too deeply");

/** The same value with U+FFFD for each half of a character in its texts and names. */
export function wellFormed(value: JsonValue): JsonValue {
  if (typeof value === "string") return value.toWellFormed();
  if (isJsonList(value)) return value.map(wellFormed);
  if (!isJsonObject(value)) return value;
  return new Map([...value].map(([name, item]) => [name.toWellFormed(), wellFormed(item)]));
}

/** Any number as one of JavaScript, a long integer rounded. Null for everything else. */
export function asNumber(value: JsonValue | undefined): number | null {
  if (value instanceof Float) return value.value;
  return typeof value === "number" || typeof value === "bigint" ? Number(value) : null;
}

/** What `if value:` asks in Python: 0 and what is empty are false. */
export function isTruthy(value: JsonValue | undefined): boolean {
  if (value instanceof Map) return value.size > 0;
  if (isJsonList(value)) return value.length > 0;
  return Boolean(value instanceof Float ? value.value : value);
}

/** What str(value) is in Python. A field that should be a text may be anything in an odd entry. */
export function pythonStr(value: JsonValue): string {
  if (typeof value === "string") return value;
  if (value === null) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  const within = (item: JsonValue): string => (typeof item === "string" ? pythonRepr(item) : pythonStr(item));
  if (isJsonList(value)) return `[${value.map(within).join(", ")}]`;
  if (value instanceof Map) return `{${[...value].map(([key, item]) => `${within(key)}: ${within(item)}`).join(", ")}}`;
  return writeJson(value);
}

/** The value in a text. JsonError if there is none, or if other programs could not read it. */
export function parseJson(text: string, depthMax = DEPTH_MAX): JsonValue {
  return new Parser(text, depthMax, "strict", false).whole();
}

/** The same, but a number that is too large is an infinite Float. That cannot be written, so look at it before you give it back. */
export function parseOpenJson(text: string): JsonValue {
  return new Parser(text, DEPTH_MAX, "open", false).whole();
}

/**
 * The same for a text that a Python program may have written. NaN, and a number that is too large,
 * become null: nothing else than Python could read them in an answer.
 */
export function parsePythonJson(text: string): JsonValue {
  return new Parser(text, DEPTH_MAX, "python", false).whole();
}

/**
 * The same, or undefined if there is none: of what an agent prints, millions of lines may be
 * something else. Whoever names a `depthMax` gets a JsonError if the text goes deeper than that.
 */
export function pythonJsonIn(text: string, depthMax?: number): JsonValue | undefined {
  try {
    return new Parser(text, depthMax ?? DEPTH_MAX, "python", true).whole();
  } catch (error) {
    if (error === NO_JSON || (error === TOO_DEEP && depthMax === undefined)) return undefined;
    throw error;
  }
}

type Dialect = "strict" | "open" | "python";

class Parser {
  readonly #text: string;
  readonly #depthMax: number;
  readonly #dialect: Dialect;
  readonly #isQuiet: boolean;
  #at = 0;

  constructor(text: string, depthMax: number, dialect: Dialect, isQuiet: boolean) {
    this.#text = text;
    this.#depthMax = depthMax;
    this.#dialect = dialect;
    this.#isQuiet = isQuiet;
  }

  whole(): JsonValue {
    const value = this.#value(0);
    if (this.#next() !== undefined) throw this.#error("more text after the end");
    return value;
  }

  /** The next character that is no white space, which has four kinds in JSON. */
  #next(): string | undefined {
    for (;;) {
      const char = this.#text[this.#at];
      if (char !== " " && char !== "\n" && char !== "\r" && char !== "\t") return char;
      this.#at += 1;
    }
  }

  #value(depth: number): JsonValue {
    const char = this.#next();
    if (depth >= this.#depthMax) throw this.#isQuiet ? TOO_DEEP : this.#error(TOO_DEEP.message);
    if (char === '"') return this.#string();
    if (char === "{" || char === "[") {
      this.#at += 1;
      return char === "{" ? this.#object(depth + 1) : this.#list(depth + 1);
    }
    if (char === "t" || char === "f" || char === "n") {
      const [word, value] = WORDS[char];
      if (!this.#text.startsWith(word, this.#at)) throw this.#error("expected a value");
      this.#at += word.length;
      return value;
    }
    return this.#number();
  }

  #object(depth: number): JsonObject {
    const found = new Map<string, JsonValue>();
    if (this.#next() === "}") {
      this.#at += 1;
      return found;
    }
    do {
      if (this.#next() !== '"') throw this.#error("expected a name in double quotes");
      const key = this.#string();
      if (this.#next() !== ":") throw this.#error("expected ':'");
      this.#at += 1;
      found.set(key, this.#value(depth));
    } while (this.#goesOn("}"));
    return found;
  }

  #list(depth: number): readonly JsonValue[] {
    const found: JsonValue[] = [];
    if (this.#next() === "]") {
      this.#at += 1;
      return found;
    }
    do found.push(this.#value(depth));
    while (this.#goesOn("]"));
    return found;
  }

  /** Whether a comma follows. If not, it has to be the end. */
  #goesOn(end: "}" | "]"): boolean {
    const char = this.#next();
    if (char !== "," && char !== end) throw this.#error(`expected ',' or '${end}'`);
    this.#at += 1;
    return char === ",";
  }

  #string(): string {
    const start = this.#at;
    let end = start;
    let slashes: number;
    do {
      end = this.#text.indexOf('"', end + 1);
      if (end < 0) throw this.#error("a text without an end");
      slashes = 0;
      while (this.#text[end - 1 - slashes] === "\\") slashes += 1;
    } while (slashes % 2 === 1); // Then this quote belongs to the text.
    this.#at = end + 1;
    try {
      return JSON.parse(this.#text.slice(start, end + 1)) as string;
    } catch {
      throw this.#error("bad text", start);
    }
  }

  #number(): number | bigint | Float | null {
    const start = this.#at;
    const word = this.#dialect === "python" && PYTHON_WORDS.find((one) => this.#text.startsWith(one, start));
    if (word) {
      this.#at += word.length;
      return null;
    }
    let end = start;
    while ("+-.0123456789Ee".includes(this.#text[end] || " ")) end += 1;
    const digits = this.#text.slice(start, end);
    const match = NUMBER.exec(digits);
    if (match === null) throw this.#error("expected a value");
    const isInteger = match[1] === undefined && match[2] === undefined;
    if (isInteger && digits.length > DIGITS_MAX) throw this.#error("a number is too long");
    const number = Number(digits);
    const isTooLarge = !isInteger && !Number.isFinite(number);
    if (isTooLarge && this.#dialect === "strict") throw this.#error("a number is too large");
    this.#at = end;
    if (isTooLarge && this.#dialect === "python") return null;
    if (!isInteger) return new Float(number);
    if (!Number.isSafeInteger(number)) return BigInt(digits);
    return number === 0 ? 0 : number; // Python has no -0 among its integers.
  }

  #error(what: string, at = this.#at): JsonError {
    if (this.#isQuiet) return NO_JSON;
    const before = this.#text.slice(0, at).split("\n");
    return new JsonError(`${what}: line ${before.length} column ${(before.at(-1) ?? "").length + 1}`);
  }
}

/**
 * The text of a value, like json.dumps(value, ensure_ascii=False, indent=indent or None).
 * Half an emoji becomes U+FFFD: written as `\ud83d`, it would break in other programs.
 */
export function writeJson(value: Writable, indent = 0): string {
  return written(value, indent, "\n");
}

function written(value: Writable, indent: number, line: string): string {
  if (typeof value === "string") return JSON.stringify(value.toWellFormed());
  if (value instanceof Float) return floatText(value.value);
  if (typeof value === "number" && !Number.isSafeInteger(value)) return floatText(value);
  if (value === null || typeof value !== "object") return String(value);
  const inner = line + " ".repeat(indent);
  const [open, close, items] = isList(value)
    ? ["[", "]", value.map((item) => written(item, indent, inner))]
    : ["{", "}", fields(value).map(([key, item]) => `${written(key, 0, "")}: ${written(item, indent, inner)}`)];
  if (items.length === 0) return open + close;
  if (indent === 0) return open + items.join(", ") + close;
  return open + inner + items.join(`,${inner}`) + line + close;
}

/** As repr() writes it: always with a point or an exponent, so that it stays a float. */
function floatText(value: number): string {
  if (!Number.isFinite(value)) throw new RangeError(`${value} is not in JSON`);
  const [digits = "", exponent = ""] = value.toExponential().split("e");
  const size = Number(exponent);
  if (size < -4 || size >= 16) return `${digits}e${exponent[0]}${exponent.slice(1).padStart(2, "0")}`;
  const text = Object.is(value, -0) ? "-0" : String(value);
  return text.includes(".") ? text : `${text}.0`;
}

function isList(value: object): value is readonly Writable[] {
  return Array.isArray(value);
}

type Fields = ReadonlyMap<string, Writable> | { readonly [key: string]: Writable | undefined };

function fields(value: Fields): [string, Writable][] {
  const all = value instanceof Map ? [...value] : Object.entries(value);
  return all.filter((field): field is [string, Writable] => field[1] !== undefined);
}
