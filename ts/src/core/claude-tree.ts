/**
 * Finds the lines of a conversation in a file of Claude Code, in which each line hangs on another one.
 *
 * Edited messages and conversations on the side are in the same file, as other branches. What
 * counts is the last main line. A compaction begins a new line, but names the one before it: what
 * was said is still there, and counts more than the summary.
 */

import type { JsonObject } from "../os/json.ts";
import type { LinesFile } from "../os/lines.ts";
import { Waiting } from "./claude-queue.ts";
import { isSummary } from "./claude-words.ts";
import type { Gaps } from "./gaps.ts";
import { mayHaveWords, objectIn, objectsIn, objectsOf, textIn } from "./json-lines.ts";

/** Lines that are not in the conversation, but next to it. Most have been seen, all are known. */
const BESIDE: readonly string[] = `agent-color agent-name agent-setting ai-title api-request api-request-blob
  api-request-route api-request-shape atis-latch attribution-snapshot call-started content-replacement cost-state
  custom-title data-flow-incomplete data-flow-records derived-from file-history-delta file-history-snapshot
  last-prompt mode permission-mode pr-link progress session-owner speculation-accept summary system tag
  task-summary tools-used worktree-state`.split(/\s+/);
/** Fields of every line. None of them has words of the conversation. */
const ENVELOPE: readonly string[] = `cwd entrypoint gitBranch parentUuid sessionId slug timestamp type userType uuid
  version`.split(/\s+/);
/** The parent of a line that does not say what it hangs on. No line has this uuid. */
const NOBODY = "";
/** How each line begins. There may be no more of one that is too long, or broken. */
const BEGIN = /^\{"parentUuid":(?:"([^"\\]+)"|null),(?:"logicalParentUuid":"([^"\\]+)",)?"isSidechain":(true|false)\b/;
const BEGIN_MAX = 300;

/** What the first look keeps of a line. */
interface Node {
  readonly at: number;
  readonly uuid: string;
  /** Null if nothing came before it. */
  readonly parent: string | null;
  readonly isSide: boolean;
  /** Whether the user or the assistant may say something in it. */
  readonly speaks: boolean;
  /** The message of the assistant that it is a piece of. */
  readonly message: string | null;
  readonly calls: readonly string[];
  readonly results: readonly string[];
  /** Whether it stands for what came before. */
  readonly isSummary: boolean;
  /** Whether it cannot be read. */
  readonly isLost: boolean;
}

interface Tree {
  readonly nodes: ReadonlyMap<string, Node>;
  /** The places of the lines that cannot be read. */
  readonly lost: readonly number[];
  readonly waiting: Waiting;
}

export interface MainLine {
  /** The uuids of its lines, by their places in the file. */
  readonly lines: ReadonlyMap<number, string>;
  readonly waiting: Waiting;
}

/** The first look at a file, from the byte `start` on. */
export async function findMainLine(file: LinesFile, start: number, gaps: Gaps): Promise<MainLine> {
  const tree = await treeIn(file, start, gaps);
  const line = await mainLine(file, tree, start > 0, gaps);
  return { lines: new Map(line.map(({ at, uuid }) => [at, uuid])), waiting: tree.waiting };
}

/** A line of a type that nobody has asked for. */
export function countOther(type: string, fields: JsonObject, gaps: Gaps): void {
  if (!BESIDE.includes(type)) countUnknown(type, fields, gaps);
}

export function countUnknown(kind: string, fields: JsonObject, gaps: Gaps): void {
  if (mayHaveWords(new Map([...fields].filter(([name]) => !ENVELOPE.includes(name))))) gaps.unknown(kind);
}

/** All lines that hang on each other, by their uuid. One that is there twice counts once. */
async function treeIn(file: LinesFile, start: number, gaps: Gaps): Promise<Tree> {
  const nodes = new Map<string, Node>();
  const lost: number[] = [];
  const waiting = new Waiting();
  for await (const { at, fields } of objectsIn(file, gaps, start)) {
    const [uuid, type] = [textIn(fields, "uuid") || null, textIn(fields, "type") ?? ""];
    if (fields === null) lost.push(at);
    else if (type === "queue-operation") waiting.take(fields, at, gaps);
    else if (uuid === null) countOther(type, fields, gaps);
    else if (!nodes.has(uuid)) nodes.set(uuid, nodeOf(at, uuid, type, fields));
  }
  return { nodes, lost, waiting };
}

function nodeOf(at: number, uuid: string, type: string, fields: JsonObject): Node {
  const message = objectIn(fields, "message");
  const blocks = objectsOf(message?.get("content"));
  const ids = (name: string): string[] => blocks.map((block) => textIn(block, name)).filter((id) => id !== null);
  const isQueued = type === "attachment" && textIn(objectIn(fields, "attachment"), "type") === "queued_command";
  const words = textIn(message, "content") ?? textIn(blocks[0] ?? null, "text") ?? "";
  const isBoundary = type === "system" && textIn(fields, "subtype") === "compact_boundary";
  const isFirst = fields.get("parentUuid") === null;
  return {
    at,
    uuid,
    parent: textIn(fields, "parentUuid") ?? textIn(fields, "logicalParentUuid") ?? (isFirst ? null : NOBODY),
    isSide: fields.get("isSidechain") === true,
    speaks: type === "user" || type === "assistant" || isQueued,
    message: type === "assistant" ? textIn(message, "id") : null,
    calls: type === "assistant" ? ids("id") : [],
    results: type === "user" ? ids("tool_use_id") : [],
    isSummary: isBoundary || (type === "user" && (fields.get("isCompactSummary") === true || isSummary(words))),
    isLost: false,
  };
}

/** What can still be told of a line that cannot be read. */
async function lostNode(file: LinesFile, at: number): Promise<Node> {
  const [, parent, logical, side] = BEGIN.exec((await file.bytesAt(at, BEGIN_MAX)).toString("latin1")) ?? [];
  const nothing = { speaks: false, message: null, calls: [], results: [], isSummary: false };
  return { at, uuid: NOBODY, parent: parent ?? logical ?? NOBODY, isSide: side === "true", ...nothing, isLost: true };
}

/** The lines of the last main line. */
async function mainLine(file: LinesFile, { nodes, lost }: Tree, isCut: boolean, gaps: Gaps): Promise<Node[]> {
  const all = [...nodes.values()].filter(({ isSide }) => !isSide);
  const last = all.findLast(({ speaks }) => speaks);
  const seen = new Set<Node>();
  let left = lost.length;
  /** For a parent that is not there: the last line before that cannot be read. */
  const inItsPlace = async ({ at, isLost }: Node): Promise<Node | undefined> => {
    for (; left > 0; left -= 1) {
      const place = lost[left - 1] ?? 0;
      const node = place < at ? await lostNode(file, place) : null;
      if (node?.isSide === false) return node;
    }
    const spoken = isLost ? all.findLast((node) => node.speaks && node.at < at) : undefined;
    if (spoken !== undefined) gaps.note("what came before a missing line was taken from its place in the file");
    return spoken;
  };
  for (let node = last; node !== undefined; ) {
    seen.add(node);
    const { parent }: Node = node;
    const before: Node | undefined = parent === null ? undefined : (nodes.get(parent) ?? (await inItsPlace(node)));
    if (before !== undefined && before.at > node.at) gaps.note("its lines are not in their order");
    if (before === undefined || seen.has(before)) {
      if (node.isSummary) gaps.note("it begins with a summary, and what that stands for is not in its file");
      else if (node.parent !== null && !node.isLost && !isCut) gaps.note("what came before was not found in its file");
      break;
    }
    node = before;
  }
  const line = [...seen].filter(({ isSide, isLost }) => !isSide && !isLost);
  const hasSide = [...seen].some(({ isSide }) => isSide);
  if (hasSide) gaps.note("a conversation on the side is in the middle of it, and is left out");
  return [...line, ...besides(all, new Set(line)), ...(last === undefined ? [] : behind(all, last))];
}

/**
 * What belongs to a line and does not hang on it. If the assistant calls several tools at once, the
 * next message hangs on the last result only, and the others are branches without an end.
 */
function besides(all: readonly Node[], line: ReadonlySet<Node>): Node[] {
  const messages = new Set([...line].map(({ message }) => message).filter((id) => id !== null));
  const pieces = all.filter((node) => !line.has(node) && node.message !== null && messages.has(node.message));
  const calls = new Set([...line, ...pieces].flatMap((node) => node.calls));
  for (const { results } of line) results.forEach((id) => calls.delete(id));
  const results = all.filter((node) => !line.has(node) && node.results.some((id) => calls.delete(id)));
  return [...pieces, ...results];
}

/** What hangs on the last message. Nobody speaks there, but of an unknown kind it may have words. */
function behind(all: readonly Node[], last: Node): Node[] {
  const found = new Set([last.uuid]);
  return all.filter(({ at, uuid, parent }) => {
    const isBehind = at > last.at && parent !== null && found.has(parent);
    if (isBehind) found.add(uuid);
    return isBehind;
  });
}
