/**
 * Reads a conversation of Claude Code. The first look at its file finds the lines that count, and the
 * second one takes the words out of them.
 */

import { isJsonObject, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { LinesFile, ShrunkError } from "../os/lines.ts";
import type { Waiting } from "./claude-queue.ts";
import { countOther, countUnknown, findMainLine } from "./claude-tree.ts";
import { saidIn } from "./claude-words.ts";
import { Gaps } from "./gaps.ts";
import { beginOf, blocksOf, objectIn, objectsIn, stampIn, textIn, wordsOf } from "./json-lines.ts";
import type { SpokenTurns } from "./spoken-turns.ts";

/** What the program gives to the model next to the words of the user. */
const ATTACHED: readonly string[] = `agent_listing_delta agent_mention already_read_file async_hook_response
  auto_mode auto_mode_exit auto_mode_rules budget_usd command_permissions compact_file_reference
  compaction_reminder context_efficiency credential_org critical_system_reminder current_session_memory date
  date_change deferred_tools_delta deferred_tools_record diagnostics directory dynamic_skill edited_image_file
  edited_text_file environment file goal_status hook_additional_context hook_blocking_error hook_cancelled
  hook_error_during_execution hook_non_blocking_error hook_permission_decision hook_stopped_continuation
  hook_success hook_system_message inlined_image_paths instructions invoked_skills max_turns_reached
  mcp_instructions_delta mcp_resource model nested_memory new_directory new_file opened_file_in_ide output_style
  output_token_usage pdf_reference plan_file_reference plan_mode plan_mode_exit plan_mode_reentry
  prompt_render_point prompt_snapshot read_truncation_notice relevant_memories remote_session_change
  selected_lines_in_ide session_context session_cron_carry silent_turn_reminder skill_discovery skill_listing
  structured_output task_reminder task_status team_context teammate_mailbox thinking_drop todo_reminder
  token_usage total_tokens_reminder ultra_effort_enter ultrathink_effort verify_plan_reminder`.split(/\s+/);
/** Who else speaks in the name of the user. */
const NOT_THE_USER: readonly string[] = ["auto-continuation", "coordinator", "peer", "task-notification"];
const THE_USER: readonly string[] = ["channel", "human"];
const FILES: readonly string[] = ["document", "image"];

/** With these the assistant asks the user, and what comes back is from him. */
const ASKING: readonly string[] = ["AskUserQuestion", "ExitPlanMode"];
/** So begins what comes back if he has refused a call. His reason, if he gives one, is the rest. */
const REFUSED = "The user doesn't want to ";

export async function readClaudeCode(path: string, turns: SpokenTurns, gaps: Gaps): Promise<void> {
  const file = await LinesFile.open(path);
  try {
    const start = beginOf(file.size, gaps);
    const { lines, waiting } = await findMainLine(file, start, gaps);
    const reader = new Reader(turns, gaps, waiting);
    let left = lines.size;
    // What cannot be read is in the gaps already.
    for await (const { at, fields } of objectsIn(file, new Gaps(), start, file.size, (place) => lines.has(place))) {
      if (fields === null || fields.get("uuid") !== lines.get(at)) throw new ShrunkError();
      reader.take(fields, at);
      left -= 1;
    }
    if (left > 0) throw new ShrunkError();
    gaps.count("waiting", waiting.left);
  } finally {
    await file.close();
  }
}

/** Takes the words out of the lines of the main line, one after the other. */
class Reader {
  readonly #turns: SpokenTurns;
  readonly #gaps: Gaps;
  readonly #waiting: Waiting;
  /** The calls that are questions to the user. */
  readonly #asked = new Set<string>();

  constructor(turns: SpokenTurns, gaps: Gaps, waiting: Waiting) {
    this.#turns = turns;
    this.#gaps = gaps;
    this.#waiting = waiting;
  }

  /** `place` is where the line begins in the file. */
  take(fields: JsonObject, place: number): void {
    const type = textIn(fields, "type") ?? "";
    if (type === "user") this.#user(fields, place);
    else if (type === "assistant") this.#assistant(fields);
    else if (type === "attachment") this.#attachment(fields, place);
    else countOther(type, fields, this.#gaps);
  }

  #user(fields: JsonObject, place: number): void {
    if (fields.get("isMeta") === true || fields.get("isCompactSummary") === true || !this.#isHis(fields)) {
      // It may have stood in the queue all the same, such as a message that comes every hour.
      const text = textIn(objectIn(fields, "message"), "content");
      if (text !== null) this.#waiting.said(text, place);
      return;
    }
    // That the user has stopped it comes that way. If there is more, it is not from him.
    const isTyped = textIn(fields, "rowSource") !== "harness";
    this.#words(this.#contentOf(fields, "user"), stampIn(fields), place, isTyped);
  }

  /** Whether something in the name of the user is from him. */
  #isHis(fields: JsonObject): boolean {
    const origin = textIn(objectIn(fields, "origin"), "kind");
    if (origin === null || THE_USER.includes(origin)) return true;
    if (!NOT_THE_USER.includes(origin)) this.#gaps.unknown(`user/${origin}`);
    return false;
  }

  /** What the message of a line has in it. Each one has something. */
  #contentOf(fields: JsonObject, kind: string): JsonValue | undefined {
    const message = fields.get("message");
    if (isJsonObject(message) && message.has("content")) return message.get("content");
    this.#gaps.unknown(kind);
    return undefined;
  }

  /** A message that the user has sent while the assistant was at work is kept as an attachment. */
  #attachment(fields: JsonObject, place: number): void {
    const attachment = objectIn(fields, "attachment");
    if (attachment === null) return this.#gaps.unknown("attachment");
    const type = textIn(attachment, "type") ?? "";
    if (type !== "queued_command") {
      if (!ATTACHED.includes(type)) countUnknown(`attachment/${type}`, attachment, this.#gaps);
      return;
    }
    const mode = textIn(attachment, "commandMode") ?? "prompt";
    if (attachment.get("isMeta") === true || NOT_THE_USER.includes(mode)) return;
    if (mode !== "prompt") return this.#gaps.unknown(`attachment/queued_command/${mode}`);
    if (!this.#isHis(fields) || !this.#isHis(attachment)) return;
    if (!attachment.has("prompt")) this.#gaps.unknown("attachment/queued_command");
    this.#words(attachment.get("prompt"), stampIn(fields), place, true, "attachment/queued_command");
  }

  /** What stands in the name of the user: words, files, and the results of tools. */
  #words(content: JsonValue | undefined, at: string | null, place: number, isTyped: boolean, kind = "user"): void {
    const words: string[] = [];
    const files: string[] = [];
    for (const block of blocksOf(content, kind, this.#gaps)) {
      const type = textIn(block, "type") ?? "";
      if (type === "text") words.push(...this.#wordsIn(wordsOf(block, "text", "user/text", this.#gaps), at));
      else if (FILES.includes(type)) files.push(type);
      else if (type === "tool_result") this.#result(type, block, at);
      else countUnknown(`user/${type}`, block, this.#gaps);
    }
    if (!isTyped && words.length + files.length > 0) return this.#gaps.unknown("user/harness");
    if (words.length + files.length > 0) this.#turns.mark(); // Each message is a turn.
    if (words.length > 0) this.#turns.say("user", words.join("\n"), at);
    if (words.length > 0) this.#waiting.said(words.join("\n"), place);
    for (const type of files) this.#turns.addTo("user", { type }, at);
    this.#gaps.count("pictures", files.length);
  }

  #wordsIn(text: string, at: string | null): string[] {
    const said = saidIn(text);
    if (said.kind === "output") this.#turns.addTo("user", { type: "tool_result", text: said.text }, at);
    if (said.kind === "interrupted") this.#turns.add({ type: "interrupted" });
    if (said.kind === "unknown") this.#gaps.unknown("user/text");
    if (said.kind !== "words") return [];
    if (said.isAfterReminder) this.#gaps.count("reminders");
    return [said.text];
  }

  #assistant(fields: JsonObject): void {
    const [message, at] = [objectIn(fields, "message"), stampIn(fields)];
    // The program writes these in the place of an answer. Their words may name an account.
    if (fields.get("isApiErrorMessage") === true) return this.#turns.addTo("assistant", { type: "error" }, at);
    if (textIn(message, "model") === "<synthetic>") return;
    for (const block of blocksOf(this.#contentOf(fields, "assistant"), "assistant", this.#gaps)) {
      const type = textIn(block, "type") ?? "";
      if (type === "text" || type === "thinking") this.#said(type, block, at, textIn(message, "id"));
      else if (type.endsWith("tool_use")) this.#call(block, at);
      else if (type.endsWith("tool_result")) this.#result(type, block, at);
      // Nobody can read those.
      else if (type !== "redacted_thinking") countUnknown(`assistant/${type}`, block, this.#gaps);
    }
  }

  #said(type: "text" | "thinking", block: JsonObject, at: string | null, message: string | null): void {
    const text = wordsOf(block, type, `assistant/${type}`, this.#gaps);
    if (text === "") return;
    if (type === "text") this.#turns.say("assistant", text, at, message);
    else this.#turns.addTo("assistant", { type, text }, at);
  }

  #call(block: JsonObject, at: string | null): void {
    const [id, name] = [textIn(block, "id") ?? undefined, textIn(block, "name") ?? ""];
    const isAsking = ASKING.includes(name);
    if (isAsking && id !== undefined) this.#asked.add(id);
    if (!block.has("input")) countUnknown(`assistant/${textIn(block, "type")}`, block, this.#gaps);
    const input = writeJson(block.get("input") ?? null);
    const part = { type: "tool_call", call_id: id, name, input, with_user: isAsking || undefined };
    this.#turns.addTo("assistant", part, at);
  }

  #result(kind: string, block: JsonObject, at: string | null): void {
    const texts: string[] = [];
    const files: string[] = [];
    if (!block.has("content")) countUnknown(kind, block, this.#gaps);
    for (const one of blocksOf(block.get("content"), kind, this.#gaps)) {
      const type = textIn(one, "type") ?? "";
      if (type === "text") texts.push(wordsOf(one, "text", `${kind}/text`, this.#gaps));
      else if (type === "tool_reference") texts.push(textIn(one, "tool_name") ?? "");
      else if (FILES.includes(type)) files.push(type);
      else countUnknown(`${kind}/${type}`, one, this.#gaps);
    }
    const [id, text] = [textIn(block, "tool_use_id") ?? undefined, texts.join("\n")];
    const hasFailed = block.get("is_error") === true;
    const isHis = (id !== undefined && this.#asked.has(id)) || (hasFailed && text.startsWith(REFUSED));
    const marks = { is_error: hasFailed || undefined, with_user: isHis || undefined };
    this.#turns.addTo("assistant", { type: "tool_result", call_id: id, text, ...marks }, at);
    for (const type of files) this.#turns.add({ type });
  }
}
