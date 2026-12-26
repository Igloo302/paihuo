/** What is missing in a conversation, and why, in one line for the one who has asked for it. */

const NAMES_MAX = 10;
/** The names of kinds come from a file that anybody may have written. */
const NAME = /^[\w./-]{1,60}$/;
const FILE_LIMIT = "because a file has at most 50 MB";

/** [for one, for more]. "#" is the number. */
const WORDS = {
  unreadable: ["1 line of its file cannot be read", "# lines of its file cannot be read"],
  long: ["1 line of its file is longer than 32 MB", "# lines of its file are longer than 32 MB"],
  pictures: [
    "1 picture or other file that the user has sent is left out",
    "# pictures or other files that the user has sent are left out",
  ],
  reminders: [
    "a <system-reminder> before words of the user is left out, and may be from him",
    "# times a <system-reminder> before words of the user is left out, and may be from him",
  ],
  waiting: [
    "1 message of the user was still waiting for the agent",
    "# messages of the user were still waiting for the agent",
  ],
  elsewhere: [
    "1 message of the assistant is not where its words are kept",
    "# messages of the assistant are not where their words are kept",
  ],
  unsaid: [
    "1 message in the name of the user is not where his words are kept",
    "# messages in the name of the user are not where his words are kept",
  ],
  parts: [
    `the oldest thought, tool call or result is left out, ${FILE_LIMIT}`,
    `the oldest # thoughts, tool calls and results are left out, ${FILE_LIMIT}`,
  ],
  turns: [`the oldest turn is left out, ${FILE_LIMIT}`, `the oldest # turns are left out, ${FILE_LIMIT}`],
} as const;

type Gap = keyof typeof WORDS;

export class Gaps {
  readonly #notes = new Set<string>();
  readonly #counts = new Map<Gap, number>();
  readonly #kinds = new Set<string>();
  #unknown = 0;

  note(reason: string): void {
    this.#notes.add(reason);
  }

  count(gap: Gap, more = 1): void {
    this.#counts.set(gap, (this.#counts.get(gap) ?? 0) + more);
  }

  /** Something that paihuo does not know, and that may have words. */
  unknown(kind: string): void {
    this.#unknown += 1;
    this.#kinds.add(NAME.test(kind) ? kind : "without a name");
  }

  /** Null if nothing is missing. */
  reason(): string | null {
    const known = (Object.keys(WORDS) as Gap[]).map((gap) => {
      const count = this.#counts.get(gap) ?? 0;
      return count === 0 ? "" : WORDS[gap][count === 1 ? 0 : 1].replace("#", String(count));
    });
    return [...this.#notes, this.#unknownWords(), ...known].filter(Boolean).join("; ") || null;
  }

  #unknownWords(): string {
    if (this.#unknown === 0) return "";
    const names = [...this.#kinds].slice(0, NAMES_MAX).join(", ");
    const more = this.#kinds.size > NAMES_MAX ? ` and ${this.#kinds.size - NAMES_MAX} more` : "";
    const what = this.#unknown === 1 ? "1 entry of an unknown kind is" : `${this.#unknown} entries of unknown kinds are`;
    return `${what} left out (${names}${more})`;
  }
}
