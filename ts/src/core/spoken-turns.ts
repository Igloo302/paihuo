/**
 * Puts a conversation together: who has said what, and what happened between the words.
 *
 * A turn is one message. What is not said, such as a tool call and its result, goes into the
 * `parts` of the turn that it belongs to, in the order in which it happened. There is also what the
 * user has answered to a question of the assistant: the program keeps it as the result of a tool.
 */

import type { Gaps } from "./gaps.ts";

/** Of all turns, in bytes. The whole file has at most 50 MB. */
const TURNS_MAX = 49_900_000;
/** Stands in `parts` for the words of the turn itself. */
const WORDS = '{"type":"text"}';
/** What a turn needs next to its words and its parts, at most, in bytes. */
const AROUND = 100;

export type Role = "user" | "assistant";
/**
 * Something that nobody has said: "thinking", "tool_call", "tool_result", "interrupted", "error", or
 * the kind of a file that somebody has sent, such as "image".
 */
export interface Part {
  readonly type: string;
  readonly [field: string]: string | true | undefined;
}

interface Turn {
  readonly role: Role;
  at: string | null;
  /** As it stands in JSON, without its quotes. */
  text: string;
  /** Each one as JSON. Those before `from` had to go. */
  readonly parts: string[];
  from: number;
  /** Of which message of the program its last words were. */
  message: string | null;
}

export class SpokenTurns {
  readonly #gaps: Gaps;
  readonly #most: number;
  readonly #turns: Turn[] = [];
  /** The turn that others can still go to. */
  #current: Turn | null = null;
  #size = 0;
  /** All turns before this one have no parts any more, because there was no room. */
  #bare = 0;
  /** And those before this one are gone. */
  #first = 0;

  constructor(gaps: Gaps, most = TURNS_MAX) {
    this.#gaps = gaps;
    this.#most = most;
  }

  /** How many there are. */
  get count(): number {
    return this.#turns.length - this.#first;
  }

  /**
   * Words of a message. If they follow other words of the same one, they belong to the same turn:
   * a program may keep a sentence in several pieces.
   */
  say(role: Role, text: string, at: string | null = null, message: string | null = null): void {
    const now = this.#current;
    const isFollowed = now !== null && now.role === role && now.text !== "";
    const isSame = isFollowed && message !== null && now.message === message && now.parts.at(-1) === WORDS;
    // What the assistant has done before its first words belongs to them.
    const isFirst = now !== null && now.role === role && now.text === "";
    const turn = isSame || isFirst ? now : this.#begin(role, at);
    const words = JSON.stringify(text.toWellFormed()).slice(1, -1);
    if (turn.text === "") turn.parts.push(WORDS);
    turn.text += words;
    turn.at ??= at;
    turn.message = message;
    this.#grow(Buffer.byteLength(words));
  }

  /** For the turn that is there. Without one, it belongs to nothing. */
  add(part: Part): void {
    if (this.#current === null) return;
    const { type, ...fields } = part;
    const named = Object.entries(fields).filter(([, value]) => value !== undefined);
    const whole = named.map(([name, value]) => [name, typeof value === "string" ? value.toWellFormed() : value]);
    const text = JSON.stringify({ type, ...Object.fromEntries(whole) });
    this.#current.parts.push(text);
    this.#grow(Buffer.byteLength(text) + 1);
  }

  /** The same for one of the two; if it is not their turn, a new one without words begins. */
  addTo(role: Role, part: Part, at: string | null): void {
    if (this.#current?.role !== role) this.#begin(role, at);
    this.add(part);
  }

  /** The place at which the next turn begins, for cutBack(). Nothing goes to those before it. */
  mark(): number {
    this.#current = null;
    return this.#turns.length;
  }

  /** Forgets what came after a mark. */
  cutBack(mark: number): void {
    const gone = this.#turns.splice(Math.max(mark, this.#first));
    this.#size -= gone.reduce((sum, turn) => sum + sizeOf(turn), 0);
    this.#bare = Math.min(this.#bare, this.#turns.length);
    this.#current = null;
  }

  /** Each turn as JSON on one line, without spaces. */
  written(): string[] {
    return this.#turns.slice(this.#first).map(({ role, at, text, parts, from }) => {
      const left = parts.slice(from);
      const isMissing = text !== "" && !left.includes(WORDS);
      const all = isMissing ? [WORDS, ...left] : left;
      const more = all.length === 0 || (all.length === 1 && all[0] === WORDS) ? "" : `,"parts":[${all.join(",")}]`;
      return `{"role":"${role}"${at === null ? "" : `,"at":${JSON.stringify(at)}`},"text":"${text}"${more}}`;
    });
  }

  #begin(role: Role, at: string | null): Turn {
    const turn: Turn = { role, at, text: "", parts: [], from: 0, message: null };
    this.#turns.push(turn);
    this.#current = turn;
    this.#grow(AROUND);
    return turn;
  }

  /** If there is no room, what is oldest goes: first all that was not said, and then the words. */
  #grow(bytes: number): void {
    this.#size += bytes;
    while (this.#size > this.#most && (this.#dropPart() || this.#dropTurn()));
  }

  /** False if there is none left. */
  #dropPart(): boolean {
    for (; this.#bare < this.#turns.length; this.#bare += 1) {
      const turn = this.#turns[this.#bare];
      while (turn !== undefined && turn.from < turn.parts.length) {
        const part = turn.parts[turn.from] ?? "";
        turn.from += 1;
        if (part === WORDS) continue;
        turn.parts[turn.from - 1] = "";
        this.#size -= Buffer.byteLength(part) + 1;
        this.#gaps.count("parts");
        return true;
      }
      if (turn === this.#current) return false; // It may get more.
    }
    return false;
  }

  #dropTurn(): boolean {
    const turn = this.#turns[this.#first];
    if (turn === undefined) return false;
    this.#size -= sizeOf(turn);
    this.#turns[this.#first] = { ...turn, text: "", parts: [], from: 0 };
    this.#first += 1;
    this.#bare = Math.max(this.#bare, this.#first);
    if (turn === this.#current) this.#current = null;
    this.#gaps.count("turns");
    return true;
  }
}

function sizeOf({ text, parts, from }: Turn): number {
  const left = parts.slice(from).filter((part) => part !== WORDS);
  return AROUND + Buffer.byteLength(text) + left.reduce((sum, part) => sum + Buffer.byteLength(part) + 1, 0);
}
