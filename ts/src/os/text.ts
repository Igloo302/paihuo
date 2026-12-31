/**
 * Text as Python sees it: lines, white space, characters, the conclusion of a turn.
 *
 * JavaScript has other ideas of all four, and each difference would be a silent mistake: a
 * `RESULT:` line that is not found, a limit that counts an emoji twice or cuts it in half. The
 * vectors in ts/test hold both versions to the same results.
 */

const RESULT = "RESULT:";
const CONCLUSION_MAX = 300;
// \r\n counts once. The rest is what str.splitlines() takes for the end of a line.
const LINE_END = /\r\n|[\n-\r\x1c-\x1e\x85\u2028\u2029]/;
// Not \s: that has U+FEFF, and lacks U+0085 and U+001C to U+001F.
const SPACES = /[\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/;
const LOCAL_SID = /^(?:acp|cli|a2a|grokbot|gemini|doubao)-[0-9a-z-]+$/;
const DIGITS = /^[0-9]{1,4000}$/;
const strictUtf8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

function isSpace(char: string | undefined): boolean {
  // Most characters are told without the pattern: there may be millions.
  return char !== undefined && (char <= " " || char >= "\x85") && SPACES.test(char);
}

/** The lines of a text without their ends, as str.splitlines() gives them. */
export function splitLines(text: string): string[] {
  const lines = text.split(LINE_END);
  return lines.at(-1) === "" ? lines.slice(0, -1) : lines;
}

/** Without the white space around it. Not trim(), and no pattern: one may take minutes. */
export function strip(text: string): string {
  let start = 0;
  while (start < text.length && isSpace(text[start])) start += 1;
  return stripEnd(text.slice(start));
}

/** Without the white space at its end, or without one character that is there again and again. */
export function stripEnd(text: string, char?: string): string {
  let end = text.length;
  while (end > 0 && (char === undefined ? isSpace(text[end - 1]) : text[end - 1] === char)) end -= 1;
  return text.slice(0, end);
}

/** The words of a text with one space between them, whatever was there before. */
export function oneLine(text: string | null | undefined): string {
  return (text ?? "").split(SPACES).filter(Boolean).join(" ");
}

/**
 * The last line that is not blank, without the white space around it; null if there is none. Before
 * it may be millions of lines, so only what comes after the last "\n" is taken apart.
 */
export function lastLine(text: string): string | null {
  const words = stripEnd(text);
  const line = splitLines(words.slice(words.lastIndexOf("\n") + 1)).at(-1);
  return line === undefined ? null : strip(line);
}

/** What the last line with `RESULT:` says, or null if there is none. It looks from the end too. */
export function resultOf(text: string): string | null {
  for (let at = text.lastIndexOf(RESULT); at >= 0; at = at === 0 ? -1 : text.lastIndexOf(RESULT, at - 1)) {
    let start = at;
    while (start > 0 && isSpace(text[start - 1]) && !LINE_END.test(text[start - 1] ?? "")) start -= 1;
    if (start > 0 && !LINE_END.test(text[start - 1] ?? "")) continue; // It is in the middle of a line.
    const rest = text.slice(at + RESULT.length);
    const end = rest.search(LINE_END);
    return strip(end < 0 ? rest : rest.slice(0, end));
  }
  return null;
}

/**
 * Whether these lines are in a text, one right after the other. Not with includes(): somebody can
 * write two texts for which that takes minutes, and this looks at each character once or twice.
 */
export function hasLines(text: string, lines: string): boolean {
  const [all, wanted] = [`\n${text}\n`, `\n${lines}\n`];
  /** For each place in `wanted`: how much of its start has just come once more. */
  const again = new Int32Array(wanted.length);
  const next = (found: number, char: number): number => {
    let at = found;
    while (at > 0 && wanted.charCodeAt(at) !== char) at = again[at - 1] ?? 0;
    return wanted.charCodeAt(at) === char ? at + 1 : 0;
  };
  for (let at = 1, found = 0; at < wanted.length; at += 1) again[at] = found = next(found, wanted.charCodeAt(at));
  for (let at = 0, found = 0; at < all.length; at += 1) {
    found = next(found, all.charCodeAt(at));
    if (found === wanted.length) return true;
  }
  return false;
}

/** A conclusion for one row of an answer. */
export function conclusionLine(text: string | null | undefined): string {
  return firstCharacters(oneLine(text), CONCLUSION_MAX);
}

/** How many characters (code points) a text has. An emoji is one. */
export function countCharacters(text: string): number {
  let count = 0;
  for (let at = 0; at < text.length; at += widthAt(text, at)) count += 1;
  return count;
}

/** text[:count] in Python. */
export function firstCharacters(text: string, count: number): string {
  if (text.length <= count) return text;
  let end = 0;
  for (let left = count; left > 0 && end < text.length; left -= 1) end += widthAt(text, end);
  return text.slice(0, end);
}

/** text[-count:] in Python, and nothing if count is 0. */
export function lastCharacters(text: string, count: number): string {
  if (text.length <= count) return text;
  let start = text.length;
  for (let left = count; left > 0 && start > 0; left -= 1) {
    start -= start > 1 && widthAt(text, start - 2) === 2 ? 2 : 1;
  }
  return text.slice(start);
}

/** 2 for a character that JavaScript keeps in two halves. A half on its own is 1. */
function widthAt(text: string, at: number): 1 | 2 {
  return (text.codePointAt(at) ?? 0) > 0xffff ? 2 : 1;
}

/** [the text, half a character at its end]. The other half may come with the next piece. */
export function splitHalf(text: string): readonly [string, string] {
  const last = text.charCodeAt(text.length - 1);
  return last >= 0xd800 && last <= 0xdbff ? [text.slice(0, -1), text.slice(-1)] : [text, ""];
}

/** The text of a log. Broken bytes become U+FFFD, and every line ends with "\n". */
export function logText(bytes: Buffer): string {
  // Not a TextDecoder: it drops a byte order mark, and then a RESULT: after it would count.
  return bytes.toString("utf8").replace(/\r\n?/g, "\n");
}

/** The text of a file that has to be UTF-8, or null if it is not. */
export function strictText(bytes: Uint8Array): string | null {
  try {
    return strictUtf8.decode(bytes);
  } catch {
    return null;
  }
}

/**
 * Whether a text is a whole number, 0 or larger. Number() takes "", " 1" and "1e3" too. Of a very
 * long one it makes Infinity, which is as good as the number itself wherever there is a limit.
 */
export function isDigits(text: string): boolean {
  return DIGITS.test(text);
}

/** Whether a sid looks like one that paihuo made. It becomes the name of a file. */
export function isLocalSid(sid: string): boolean {
  return LOCAL_SID.test(sid);
}

/** A text in quotes as `%r` writes it. It stands in messages that people and tests know. */
export function pythonRepr(text: string): string {
  const quote = text.includes("'") && !text.includes('"') ? '"' : "'";
  const inner = text.replace(/[\\'"]|(?! )[\p{C}\p{Z}]/gu, (char) => {
    if (char === "'" || char === '"') return char === quote ? `\\${char}` : char;
    return SHORT_ESCAPES[char] ?? escaped(char.codePointAt(0) ?? 0);
  });
  return quote + inner + quote;
}

const SHORT_ESCAPES: Readonly<Record<string, string>> = { "\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r" };

function escaped(code: number): string {
  const hex = code.toString(16);
  if (code <= 0xff) return `\\x${hex.padStart(2, "0")}`;
  return code <= 0xffff ? `\\u${hex.padStart(4, "0")}` : `\\U${hex.padStart(8, "0")}`;
}
