/** Conversations as Claude Code and Codex keep them, all of them made up, and a Core that reads them. */

import assert from "node:assert/strict";
import { fstatSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { open } from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";
import { dirname, join } from "node:path";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Caller, CoreParts } from "../src/core/core.ts";
import { installation } from "./core-help.ts";

/** Stands in every field that is nobody's business. It must never be in a file of ours. */
export const LEAK = "not-for-anybody";
export const ID = "1111abcd-2222-4333-8444-55555555cdef";
export const OTHER_ID = "9999abcd-2222-4333-8444-55555555cdef";
export const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const DAY = "2026-12-24T01:02";

export interface Turn {
  readonly role: string;
  readonly at?: string;
  readonly text: string;
  readonly parts?: readonly { readonly type: string; readonly [name: string]: unknown }[];
}

export interface Handoff {
  readonly id: string;
  readonly source: { readonly [name: string]: string | null };
  readonly coverage: string;
  readonly reason: string | null;
  readonly extracted_at: string;
  readonly fingerprint: string;
  readonly turn_count: number;
  readonly turns: readonly Turn[];
  readonly files: readonly string[];
}

export interface Given {
  readonly status: number;
  readonly body: { readonly [name: string]: unknown };
  /** What is in the file; only if there is one. */
  readonly handoff: Handoff;
}

/** A conversation of Claude Code, line by line. Each line hangs on the one before it. */
export class ClaudeCode {
  readonly lines: (object | string)[] = [];
  last: string | null = null;
  #count = 0;

  /** A line of the tree. Returns its uuid. */
  add(type: string, fields: object = {}): string {
    this.#count += 1;
    const uuid = `00000000-0000-4000-8000-${String(this.#count).padStart(12, "0")}`;
    const place = { cwd: `/${LEAK}`, sessionId: LEAK, version: LEAK, gitBranch: LEAK, userType: "external", slug: LEAK };
    const timestamp = `${DAY}:${String(this.#count % 60).padStart(2, "0")}.123Z`;
    this.lines.push({ parentUuid: this.last, isSidechain: false, type, uuid, timestamp, ...place, ...fields });
    this.last = uuid;
    return uuid;
  }

  user(content: unknown, more: object = {}): string {
    const message = { role: "user", content };
    return this.add("user", { promptId: LEAK, permissionMode: LEAK, message, toolUseResult: { stdout: LEAK }, ...more });
  }

  /** One line for each block, as Claude Code writes them. */
  assistant(id: string, blocks: readonly object[], more: object = {}): string {
    for (const block of blocks) {
      const usage = { input_tokens: 5, service_tier: LEAK };
      const message = { model: LEAK, id, type: "message", role: "assistant", content: [block], stop_reason: null, usage };
      this.add("assistant", { message, requestId: LEAK, wireToolInputs: { x: LEAK }, ...more });
    }
    return this.last ?? "";
  }

  says(text: string, id = `msg_${this.#count}`): string {
    return this.assistant(id, [{ type: "text", text }]);
  }

  /** Something comes into the queue of messages, or goes. Mostly the line does not say what goes. */
  queue(operation: string, more: object = {}): void {
    this.lines.push({ type: "queue-operation", operation, timestamp: `${DAY}:00.000Z`, sessionId: LEAK, ...more });
  }

  /** What Claude Code notes down next to a conversation. */
  noise(): void {
    const words = `Words such as ${LEAK}`;
    this.lines.push(
      { type: "session-owner", accountUuid: LEAK, organizationUuid: LEAK, via: "x", sessionId: LEAK },
      { type: "api-request-blob", hash: LEAK, message: { role: "system", content: [{ type: "text", text: words }] } },
      { type: "api-request-shape", shape: { system: [{ type: "text", text: words }], tools: [{ description: words }] } },
      { type: "cost-state", totalCostUSD: 1.25, modelUsage: { [LEAK]: { costUSD: 1.25 } } },
      { type: "last-prompt", lastPrompt: words, leafUuid: LEAK },
      { type: "file-history-snapshot", snapshot: { trackedFileBackups: { [LEAK]: words } } },
      { type: "summary", summary: words, leafUuid: LEAK },
      { type: "custom-title", customTitle: words },
    );
    this.queue("enqueue", { content: words });
    this.queue("dequeue");
    for (const type of ["session_context", "prompt_snapshot", "skill_listing", "environment", "nested_memory"]) {
      this.add("attachment", { attachment: { type, content: words, context: { userEmail: LEAK } }, rendered: [{ content: words }] });
    }
    this.add("system", { subtype: "local_command", content: `<local-command-stdout>${words}</local-command-stdout>` });
  }

  text(): string {
    return this.lines.map((line) => `${typeof line === "string" ? line : JSON.stringify(line)}\n`).join("");
  }
}

/** The blocks for a call of a tool, and for what comes back. */
export const use = (id: string, name = "Bash", input: object = { command: "ls" }) => ({ type: "tool_use", id, name, input });
export const result = (id: string, content: unknown = "a\nb", more: object = {}) => [{ type: "tool_result", tool_use_id: id, content, ...more }];

/** A question and its answer, with all that stands around them. */
export function short(): ClaudeCode {
  const one = new ClaudeCode();
  one.user("Hello \u6d3e\u6d3b \u{1f600}");
  one.noise();
  one.says("Hello yourself.");
  return one;
}

/** A thread of Codex, line by line. */
export class Codex {
  readonly lines: (object | string)[] = [];
  readonly #legacy: boolean;
  #count = 0;

  constructor({ legacy = false, meta = {} }: { readonly legacy?: boolean; readonly meta?: object } = {}) {
    this.#legacy = legacy;
    const owner = { creator_user_id: LEAK, creator_account_id: LEAK, base_instructions: { text: `Words of ${LEAK}` } };
    const mode = legacy ? {} : { history_mode: "paginated" };
    this.add("session_meta", { ...owner, id: ID, session_id: ID, cwd: `/${LEAK}`, cli_version: LEAK, ...mode, ...meta });
  }

  add(type: string, payload: object): void {
    this.#count += 1;
    const timestamp = `${DAY}:${String(this.#count % 60).padStart(2, "0")}.123Z`;
    this.lines.push({ timestamp, ordinal: this.#count, type, payload });
  }

  event(type: string, more: object = {}): void {
    this.add("event_msg", { type, ...more });
  }

  item(type: string, more: object = {}): void {
    this.add("response_item", { type, internal_chat_message_metadata_passthrough: { turn_id: LEAK }, ...more });
  }

  message(role: string, text: string, more: object = {}): void {
    this.item("message", { role, content: [{ type: role === "assistant" ? "output_text" : "input_text", text }], ...more });
  }

  /** What stands before the first words of a turn. */
  begin(): void {
    const words = `Words such as ${LEAK}`;
    this.event("task_started", { turn_id: LEAK });
    this.message("developer", words);
    this.message("user", `<environment_context>${words}</environment_context>`);
    this.message("user", `# AGENTS.md instructions for /x\n${words}`);
    this.add("turn_context", { cwd: `/${LEAK}`, model: LEAK, developer_instructions: words });
    this.add("world_state", { full: true, state: { permissions: { instructions: words } } });
  }

  user(text: string, more: object = {}): void {
    this.message("user", text);
    if (this.#legacy) this.event("user_message", { message: text, images: [], local_images: [], text_elements: [], ...more });
    else this.completed("UserMessage", { content: [{ type: "text", text, text_elements: [] }], ...more });
  }

  says(text: string): void {
    const phase = { phase: "final_answer" };
    this.shows(text);
    this.message("assistant", text, phase);
  }

  /** Words of the assistant that are only an event. */
  shows(text: string, id: string = LEAK): void {
    if (this.#legacy) this.event("agent_message", { message: text });
    else this.completed("AgentMessage", { content: [{ type: "Text", text }], id });
  }

  completed(type: string, more: object): void {
    this.event("item_completed", { thread_id: LEAK, turn_id: LEAK, item: { type, id: LEAK, ...more } });
  }

  end(): void {
    this.add("token_usage_record", { thread_id: LEAK, usage: { total_tokens: 5 } });
    this.event("token_count", { rate_limits: { plan_type: LEAK, credits: { balance: LEAK } } });
    this.event("task_complete", { last_agent_message: `Words such as ${LEAK}` });
  }

  /** A whole turn. */
  turn(asked: string, answered: string): void {
    this.begin();
    this.user(asked);
    this.says(answered);
    this.end();
  }

  text(): string {
    return this.lines.map((line) => `${typeof line === "string" ? line : JSON.stringify(line)}\n`).join("");
  }
}

const RESUME = { args: ["-p", "{session}", "{prompt}"], new: ["--session-id", "{id}"], resume: ["--resume", "{id}"] };
const TARGETS = [
  { name: "claude", cmd: "claude", extract: "last-line", ...RESUME },
  // What counts is what runs, not what somebody calls it.
  { name: "my-reviewer", cmd: "/opt/bin/claude", extract: "json-field:result", ...RESUME },
  { name: "codex", cmd: "codex", extract: "json-field:item.text", ...RESUME, new: [], session_id: "json-field:thread_id" },
  { name: "once", cmd: "claude", args: ["-p", "{prompt}"], extract: "last-line" },
  { name: "other", cmd: "opencode", extract: "json-field:text", ...RESUME },
];

export type Installed = Awaited<ReturnType<typeof installed>>;

/** An installation of paihuo, and a folder of the user in which nobody has said anything yet. */
export async function installed(
  t: TestContext,
  sessions: Readonly<Record<string, object>> = {},
  logs: Readonly<Record<string, string>> = {},
  more: Partial<CoreParts> = {},
) {
  const place = installation(t, { sessions }, logs);
  const home = join(place.folder, "home");
  const { folder, clock, say } = place;
  writeFileSync(join(folder, "cli-targets.json"), JSON.stringify(TARGETS));
  writeFileSync(join(folder, "acp-targets.json"), JSON.stringify([{ name: "mock", cmd: "mock", permission: "work" }]));
  const core = await Core.prepare({ folder, home, keepDays: 0, clock, say, ...more });
  await core.begin();
  t.after(() => core.end());
  const put = (path: string, text: string | Buffer): string => {
    const file = join(home, path);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, text);
    return file;
  };
  const ask = async (fields: object): Promise<Given> => {
    const { status, body } = await core.transcript(me, new Map(Object.entries(fields)));
    const path = body["path"];
    const handoff = typeof path === "string" ? (JSON.parse(readFileSync(path, "utf8")) as Handoff) : undefined;
    return { status, body: { ...body }, handoff: handoff as Handoff };
  };
  const handoffs = (): string[] => readdirSync(join(folder, "handoffs")).sort();
  return { ...place, home, core, put, ask, handoffs };
}

export const claudePath = (id = ID, project = "-x-project"): string => `.claude/projects/${project}/${id}.jsonl`;
export const codexPath = (id = ID, time = "2026-12-24T01-02-03", suffix = ""): string =>
  `.codex/sessions/2026/12/24/rollout-${time}-${id}${suffix}.jsonl`;

/** Reads this conversation, and looks at everything that is true for all of them. */
export async function readBack(t: TestContext, one: ClaudeCode | Codex): Promise<Handoff> {
  const place = await installed(t);
  const isClaude = one instanceof ClaudeCode;
  place.put(isClaude ? claudePath() : codexPath(), one.text());
  const given = await place.ask({ target: isClaude ? "cli:claude" : "cli:codex", native_id: ID });
  assert.equal(given.status, 200, JSON.stringify(given.body));
  const text = readFileSync(String(given.body["path"]), "utf8");
  assert.equal(text.includes(LEAK), false, text);
  assert.equal(given.body["bytes"], statSync(String(given.body["path"])).size);
  assert.equal(given.body["turn_count"], given.handoff.turns.length);
  return given.handoff;
}

/** Calls `change` right before the reads of a file with these numbers; the first one is 1. */
export async function beforeRead(
  t: TestContext,
  path: string,
  isDue: (number: number) => boolean,
  change: () => void,
): Promise<void> {
  const file = await open(import.meta.filename);
  const all = Object.getPrototypeOf(file) as FileHandle;
  await file.close();
  const real = all.read as (...args: unknown[]) => Promise<unknown>;
  const { ino } = statSync(path);
  let count = 0;
  t.mock.method(all, "read", function (this: FileHandle, ...args: unknown[]) {
    if (fstatSync(this.fd).ino === ino) count += 1;
    if (fstatSync(this.fd).ino === ino && isDue(count)) change();
    return real.apply(this, args);
  } as never);
}

/** Only who has said what. */
export function words({ turns }: Handoff): string[] {
  return turns.map(({ role, text }) => `${role}: ${text}`);
}

/** [coverage, reason] */
export function cover({ coverage, reason }: Handoff): readonly [string, string | null] {
  return [coverage, reason];
}

export const FULL = ["full", null] as const;
