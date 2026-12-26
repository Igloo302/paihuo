/**
 * Finds the file of one conversation that somebody has named.
 *
 * Only names of files are looked at on the way. No other conversation is opened, and nothing here
 * can list them: whoever asks has to know the id.
 */

import { lstat, readdir } from "node:fs/promises";
import { basename, join } from "node:path";

import { describeError, errorCode, unlessGone } from "../os/errors.ts";
import { NotAFileError } from "../os/files.ts";
import { ShrunkError, stampOf } from "../os/lines.ts";
import { readClaudeCode } from "./claude-code.ts";
import type { Rollout } from "./codex-files.ts";
import { readCodex } from "./codex.ts";
import type { Gaps } from "./gaps.ts";
import type { SpokenTurns } from "./spoken-turns.ts";

const LINK = "its file is a link";
const NO_FILE = "in the place of its file is something else";
const ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
/** rollout-<time>-<thread>.jsonl, or with a second id after an edit. Old ones may be packed. */
const ROLLOUT = /^rollout-(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)-([0-9a-f-]{36})(?:_([0-9a-f-]{36}))?\.jsonl(\.\w+)?$/;

/** The programs whose conversations can be read. */
export type Program = "claude" | "codex";
/** The folder in which each of them keeps its own files. */
export type Programs = Readonly<Record<Program, string>>;

/** A conversation is there and cannot be read. The message says why. */
export class UnreadableError extends Error {
  override readonly name = "UnreadableError";
}

export interface Conversation {
  /** The file that counts. */
  readonly path: string;
  /** Changes with that file. */
  readonly stamp: string;
  read(turns: SpokenTurns, gaps: Gaps): Promise<void>;
}

/** An id in the form in which the programs write it; null if it is none. It becomes part of a path. */
export function conversationId(text: string): string | null {
  return ID.test(text) ? text.toLowerCase() : null;
}

/** What counts is what a target runs, not what somebody calls it. */
export function programOf(command: string): Program | null {
  const name = basename(command);
  return name === "claude" || name === "codex" ? name : null;
}

/** Null if there is none with this id, which has to come from conversationId(). */
export async function findConversation(program: Program, folder: string, id: string): Promise<Conversation | null> {
  return orUnreadable(async () => (program === "claude" ? findClaudeCode(folder, id) : findCodex(folder, id)));
}

/**
 * What cannot be read becomes an UnreadableError with the words of the system. If a file has changed
 * meanwhile, the caller can try again.
 */
export async function orUnreadable<T>(work: () => Promise<T>): Promise<T> {
  try {
    return await work();
  } catch (error) {
    if (error instanceof UnreadableError || error instanceof ShrunkError) throw error;
    if (errorCode(error) === "" && !(error instanceof NotAFileError)) throw error; // A mistake of ours.
    throw new UnreadableError(describeError(error), { cause: error });
  }
}

/** <folder>/projects/<a folder for each project>/<id>.jsonl */
async function findClaudeCode(folder: string, id: string): Promise<Conversation | null> {
  const root = join(folder, "projects");
  const projects = ((await unlessGone(readdir(root, { withFileTypes: true }))) ?? []).filter((entry) => entry.isDirectory());
  const looks = await Promise.allSettled(projects.map((entry) => lookAt(join(root, entry.name, `${id}.jsonl`))));
  const found = looks.flatMap((look) => (look.status === "fulfilled" && look.value !== null ? [look.value] : []));
  const [newest] = found.filter(({ isFile }) => isFile).sort((a, b) => b.changed - a.changed);
  if (newest === undefined) {
    const failed = looks.find((look) => look.status === "rejected");
    if (failed !== undefined) throw failed.reason;
    if (found[0] === undefined) return null;
    throw new UnreadableError(found[0].isLink ? LINK : NO_FILE);
  }
  return conversation(newest.path, async (turns, gaps) => {
    if (found.length > 1) gaps.note(`there are ${found.length} files with this id, and only the one written last was read`);
    await readClaudeCode(newest.path, turns, gaps);
  });
}

/** <folder>/sessions/<year>/<month>/<day>/rollout-*.jsonl, and <folder>/archived_sessions/. */
async function findCodex(folder: string, id: string): Promise<Conversation | null> {
  const names = await Promise.all(["sessions", "archived_sessions"].map((name) => {
    return unlessGone(readdir(join(folder, name), { recursive: true, withFileTypes: true }));
  }));
  const files = names.flatMap((entries) => entries ?? []).flatMap((entry) => {
    const [, time = "", thread, rollout = id, packed = ""] = ROLLOUT.exec(entry.name) ?? [];
    const path = join(entry.parentPath, entry.name);
    return thread === id ? [{ path, order: `${time} ${rollout}`, id: rollout, packed }] : [];
  });
  // Codex itself goes by the time in the name, and then by the second id, which has a time in it.
  const rollouts = files.toSorted((a, b) => (a.order < b.order ? 1 : a.order > b.order ? -1 : 0));
  const [newest] = rollouts;
  if (newest === undefined) return null;
  if (newest.packed !== "") throw new UnreadableError(`its file is packed (${newest.packed})`);
  const look = await lookAt(newest.path);
  if (look?.isFile === false) throw new UnreadableError(look.isLink ? LINK : NO_FILE);
  const readable: readonly Rollout[] = rollouts.filter(({ packed }) => packed === "");
  return conversation(newest.path, (turns, gaps) => readCodex(readable, turns, gaps));
}

async function conversation(path: string, read: Conversation["read"]): Promise<Conversation | null> {
  const stamp = await stampOf(path);
  return stamp === null ? null : { path, stamp, read: (turns, gaps) => orUnreadable(() => read(turns, gaps)) };
}

async function lookAt(path: string) {
  const found = await unlessGone(lstat(path));
  if (found === undefined) return null;
  return { path, isFile: found.isFile(), isLink: found.isSymbolicLink(), changed: found.mtimeMs };
}
