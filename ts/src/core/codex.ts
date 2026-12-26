/**
 * Reads a thread of Codex: a file with one line after the other.
 *
 * It has most things twice: as an item for the model and as an event for the screen. The words of
 * the assistant are taken from the items. Those of the user are taken from the events, because the
 * items in his name also have his settings and his folders. If he goes back some turns, a line
 * says so.
 */

import { writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { strip } from "../os/text.ts";
import { piecesOf, withFile } from "./codex-files.ts";
import type { Rollout } from "./codex-files.ts";
import { COMPLETED, EVENTS, GIVEN, INPUTS, ITEMS, LINES, SENT, SETTINGS, sentIn } from "./codex-kinds.ts";
import { Pairs } from "./codex-pairs.ts";
import type { Gaps } from "./gaps.ts";
import {
  beginOf, blocksOf, mayHaveWords, objectIn, objectsIn, objectsOf, stampIn, textIn, wordsOf,
} from "./json-lines.ts";
import type { Part, SpokenTurns } from "./spoken-turns.ts";

/** What the program says in the name of the user stands in tags, or below a title. */
const BY_PROGRAM = /^\s*(?:<|# )/;
/** With this the assistant asks the user, and what comes back is from him. */
const ASKING = "request_user_input";

/** `rollouts` are all files of the thread, the one that counts first. */
export async function readCodex(rollouts: readonly Rollout[], turns: SpokenTurns, gaps: Gaps): Promise<void> {
  const reader = new Reader(turns, gaps);
  for (const { path, end } of await piecesOf(rollouts, gaps)) {
    await withFile(path, async (file) => {
      const last = end ?? file.size;
      for await (const { fields } of objectsIn(file, gaps, beginOf(last, gaps), last)) {
        if (fields !== null) reader.take(fields);
      }
    });
  }
  reader.end();
}

/** Where a turn of Codex begins, and how many messages of the user are in it. */
interface Mark {
  readonly at: number;
  asked: number;
}

class Reader {
  readonly #turns: SpokenTurns;
  readonly #gaps: Gaps;
  /** Of all turns so far, for a user who goes back. */
  readonly #marks: Mark[] = [];
  /** Whether a line has said that this turn begins, or only the words of the user. */
  #turn: "none" | "given" | "own" = "none";
  #hasFailed = false;
  /** The last words of the user, as long as nothing else has come. */
  #last: { readonly text: string; readonly how: "event" | "item" } | null = null;
  readonly #said = new Pairs();
  readonly #asked = new Pairs();
  /** Whether there is a message of the user in each of the two forms. */
  readonly #hasAsked = { event: false, item: false };
  /** The calls that are questions to the user. */
  readonly #questions = new Set<string>();

  constructor(turns: SpokenTurns, gaps: Gaps) {
    this.#turns = turns;
    this.#gaps = gaps;
  }

  take(line: JsonObject): void {
    const [type, payload] = [textIn(line, "type") ?? "", objectIn(line, "payload")];
    if (type === "response_item" || type === "event_msg") {
      if (payload === null) this.#gaps.unknown(type);
      else if (type === "event_msg") this.#event(payload, stampIn(line));
      else this.#item(payload, stampIn(line));
    } else if (type === "compacted") this.#compacted();
    else if (!LINES.includes(type)) this.#unknown(type, payload ?? line);
  }

  end(): void {
    this.#gaps.count("elsewhere", this.#said.missing);
    const isTold = this.#hasAsked.event || !this.#hasAsked.item;
    if (isTold) this.#gaps.count("unsaid", this.#asked.missing);
    else this.#gaps.note("nothing in its file says which words are from the user");
  }

  #unknown(kind: string, fields: JsonObject): void {
    const others = [...fields].filter(([name]) => name !== "type" && name !== "timestamp");
    if (mayHaveWords(new Map(others))) this.#gaps.unknown(kind);
  }

  /** The words before a summary stay in the file. If it is the first thing in it, there are none. */
  #compacted(): void {
    if (this.#turns.count === 0) this.#gaps.note("it begins with a summary, and what that stands for is not in its file");
  }

  #item(payload: JsonObject, at: string | null): void {
    const type = textIn(payload, "type") ?? "";
    if (type === "message") this.#message(payload, at);
    else if (type === "reasoning") this.#thought(payload, at);
    else if (type.endsWith("_call")) this.#call(type, payload, at);
    else if (type.endsWith("_output")) this.#result(type, payload, at);
    else if (!ITEMS.includes(type)) this.#unknown(`response_item/${type}`, payload);
  }

  #thought(payload: JsonObject, at: string | null): void {
    const text = ["summary", "content"]
      .flatMap((name) => blocksOf(payload.get(name), "response_item/reasoning", this.#gaps))
      .map((one) => wordsOf(one, "text", `reasoning/${textIn(one, "type") ?? ""}`, this.#gaps))
      .filter(Boolean)
      .join("\n\n");
    if (text !== "") this.#add({ type: "thinking", text }, at);
  }

  #message(payload: JsonObject, at: string | null): void {
    const [role, id] = [textIn(payload, "role") ?? "", textIn(payload, "id")];
    if (role === "user") this.#inHisName(payload, id);
    if (["user", "developer", "system"].includes(role)) return;
    if (role !== "assistant") return this.#unknown(`message/${role}`, payload);
    if (!payload.has("content")) this.#gaps.unknown("message/assistant");
    const words: string[] = [];
    for (const one of blocksOf(payload.get("content"), "message/assistant", this.#gaps)) {
      const type = textIn(one, "type") ?? "";
      if (type === "output_text" || type === "text") words.push(wordsOf(one, "text", `assistant/${type}`, this.#gaps));
      else this.#unknown(`assistant/${type}`, one);
    }
    const text = words.join("");
    if (text === "") return;
    this.#said.take(id, text);
    this.#ensureTurn();
    this.#turns.say("assistant", text, at);
  }

  /** What is from him comes as an event, too. */
  #inHisName(payload: JsonObject, id: string | null): void {
    this.#hasAsked.item = true;
    const texts = objectsOf(payload.get("content")).map((one) => textIn(one, "text") ?? "");
    const his = texts.filter((text) => strip(text) !== "" && !BY_PROGRAM.test(text));
    if (his.length > 0) this.#asked.see(id, his.join("\n"));
  }

  #call(type: string, payload: JsonObject, at: string | null): void {
    const input = INPUTS.map((name) => payload.get(name) ?? null).find((one) => one !== null);
    if (input === undefined) this.#unknown(`response_item/${type}`, payload);
    const [id, name] = [textIn(payload, "call_id") ?? undefined, textIn(payload, "name") ?? type];
    const isAsking = name === ASKING;
    if (isAsking && id !== undefined) this.#questions.add(id);
    const written = typeof input === "string" ? input : writeJson(input ?? null);
    this.#add({ type: "tool_call", call_id: id, name, input: written, with_user: isAsking || undefined }, at);
    if (type === "image_generation_call") this.#turns.add({ type: "image" });
  }

  #result(kind: string, payload: JsonObject, at: string | null): void {
    // Of the tools that it has found only their names count. What they can do nobody has said.
    const found = kind === "tool_search_output" ? objectsOf(payload.get("tools")) : null;
    if (found === null && !payload.has("output")) this.#unknown(`response_item/${kind}`, payload);
    const texts = (found ?? []).map((tool) => textIn(tool, "name")).filter((name) => name !== null);
    const files: string[] = [];
    for (const one of blocksOf(payload.get("output"), `response_item/${kind}`, this.#gaps)) {
      const type = textIn(one, "type") ?? "";
      const file = GIVEN.get(type);
      if (type === "text" || type === "input_text") texts.push(wordsOf(one, "text", `${kind}/${type}`, this.#gaps));
      else if (file !== undefined) files.push(file);
      else if (type !== "encrypted_content") this.#unknown(`${kind}/${type}`, one);
    }
    const id = textIn(payload, "call_id") ?? undefined;
    const isHis = id !== undefined && this.#questions.has(id);
    this.#add({ type: "tool_result", call_id: id, text: texts.join("\n"), with_user: isHis || undefined }, at);
    for (const type of files) this.#turns.add({ type });
  }

  /** Something that the assistant has done without a word. */
  #add(part: Part, at: string | null): void {
    this.#ensureTurn();
    this.#turns.addTo("assistant", part, at);
  }

  #ensureTurn(): void {
    if (this.#turn === "none") this.#begin("own");
    this.#last = null;
  }

  #begin(how: "given" | "own"): void {
    this.#marks.push({ at: this.#turns.mark(), asked: 0 });
    this.#turn = how;
    this.#hasFailed = false;
    this.#last = null;
  }

  #endTurn(): void {
    this.#turn = "none";
    this.#last = null;
  }

  #event(payload: JsonObject, at: string | null): void {
    const type = textIn(payload, "type") ?? "";
    if (type === "task_started" || type === "turn_started") this.#begin("given");
    else if (type === "task_complete" || type === "turn_complete") {
      if (objectIn(payload, "error") !== null) this.#fail(at);
      this.#endTurn();
    } else if (type === "turn_aborted") {
      if (textIn(payload, "reason") === "interrupted") this.#turns.add({ type: "interrupted" });
      this.#endTurn();
    } else if (type === "error") this.#fail(at);
    else if (type === "thread_rolled_back") this.#goBack(payload.get("num_turns"));
    else if (type === "user_message") this.#userMessage(payload, at);
    else if (type === "agent_message") this.#shown(null, this.#messageIn(payload, type));
    else if (type === "item_completed") this.#completed(objectIn(payload, "item"), at);
    else if (!EVENTS.includes(type)) this.#unknown(`event_msg/${type}`, payload);
  }

  /** The turn has failed. The words of the error may name an account. */
  #fail(at: string | null): void {
    if (this.#turn !== "none" && !this.#hasFailed) this.#turns.addTo("assistant", { type: "error" }, at);
    this.#hasFailed = true;
  }

  /** The old form of a message. */
  #messageIn(payload: JsonObject, type: string): string {
    const text = textIn(payload, "message");
    if (text === null) this.#gaps.unknown(`event_msg/${type}`);
    return text ?? "";
  }

  #userMessage(payload: JsonObject, at: string | null): void {
    const kind = payload.get("kind") ?? "plain";
    if (typeof kind === "string" && SETTINGS.includes(kind)) return;
    if (kind !== "plain") return this.#gaps.unknown(`user_message/${typeof kind === "string" ? kind : ""}`);
    this.#user(this.#messageIn(payload, "user_message"), sentIn(payload), "event", null, at);
  }

  #completed(item: JsonObject | null, at: string | null): void {
    if (item === null) return this.#gaps.unknown("event_msg/item_completed");
    const [type, id] = [textIn(item, "type") ?? "", textIn(item, "id")];
    if (type !== "AgentMessage" && type !== "UserMessage") {
      if (!COMPLETED.includes(type)) this.#unknown(`item_completed/${type}`, item);
      return;
    }
    if (!item.has("content")) this.#gaps.unknown(`item_completed/${type}`);
    const content = blocksOf(item.get("content"), `item_completed/${type}`, this.#gaps);
    if (type === "AgentMessage") {
      return this.#shown(id, content.map((one) => wordsOf(one, "text", "assistant/text", this.#gaps)).join(""));
    }
    const texts: string[] = [];
    const files: string[] = [];
    for (const one of content) {
      const kind = textIn(one, "type") ?? "";
      const file = SENT.get(kind);
      if (kind === "text") texts.push(wordsOf(one, "text", "user/text", this.#gaps));
      else if (file !== undefined) files.push(file);
      else if (kind !== "skill" && kind !== "mention") this.#unknown(`user/${kind}`, one);
    }
    this.#user(texts.join("\n"), files, "item", id, at);
  }

  #shown(id: string | null, text: string): void {
    if (text !== "") this.#said.see(id, text);
  }

  #user(text: string, files: readonly string[], how: "event" | "item", id: string | null, at: string | null): void {
    this.#hasAsked.event = true;
    if (this.#last !== null && this.#last.how !== how && this.#last.text === text) {
      this.#last = null; // The same message in its other form.
      return;
    }
    if (strip(text) !== "") this.#asked.take(id, text);
    if (this.#turn === "given") this.#turns.mark();
    else this.#begin("own");
    const mark = this.#marks.at(-1);
    if (mark !== undefined) mark.asked += 1;
    if (text !== "") this.#turns.say("user", text, at);
    for (const type of files) this.#turns.addTo("user", { type }, at);
    this.#gaps.count("pictures", files.length);
    this.#last = { text, how };
  }

  /**
   * The user has taken back his last turns. As in Codex itself, only those count in which he has said
   * something, and the others between them go, too. If he has said several things in one of them, it
   * has two rules for what is left of it.
   */
  #goBack(count: JsonValue | undefined): void {
    if (typeof count !== "number" || count < 0) return this.#gaps.unknown("event_msg/thread_rolled_back");
    let from = this.#marks.length;
    for (let left = count; left > 0 && from > 0; ) {
      from -= 1;
      const asked = this.#marks[from]?.asked ?? 0;
      if (asked > 0) left -= 1;
      if (asked > 1) this.#gaps.note("how much the user has taken back cannot be told exactly");
    }
    const [mark] = this.#marks.splice(from);
    if (mark !== undefined) this.#turns.cutBack(mark.at);
    this.#endTurn();
  }
}
