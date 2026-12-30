/**
 * The agents of this machine, from the config files of acp:, cli: and a2a:.
 *
 * The files are read at every use, so a change needs no restart. An entry with a mistake is
 * skipped, and it harms no other.
 */

import { join, resolve } from "node:path";

import { createPrivate } from "../os/files.ts";
import { isJsonList, isJsonObject } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { expandUser } from "../os/paths.ts";
import { pythonRepr, strip } from "../os/text.ts";
import { isHttpUrl } from "../os/url.ts";
import { extractOf } from "./conclusion.ts";
import { readConfig } from "./config-file.ts";
import type { Row } from "./session.ts";

export const TIMEOUT_SEC = 600;
export const TIMEOUT_MAX_SEC = 86_400;
const FILES = {
  acp: "acp-targets.json",
  cli: "cli-targets.json",
  a2a: "a2a-targets.json",
  nodes: "nodes.json",
} as const;
const SCRIPT = /\.(?:py|js|mjs|cjs|sh)$/;
// Permission rules such as Bash(./test.sh) or mcp__*,Edit(src/**), also after --name=.
// The class is what \w is in Python.
const RULE = /^(?:--[\p{L}\p{N}_-]+=)?(?:[\p{L}\p{N}_*:-]+[, ]+)*[\p{L}\p{N}_]+\(/u;

export interface AcpTarget {
  readonly name: string;
  readonly cmd: string;
  readonly args: readonly string[];
  readonly permission: "work" | "readonly";
  /** Seconds for one turn. */
  readonly timeout: number;
}

export interface CliTarget {
  readonly name: string;
  readonly cmd: string;
  readonly args: readonly string[];
  /** As it is in the file, and later in the entry of the session. For its meaning see extractOf(). */
  readonly extract: string;
  readonly timeout: number;
  /** Null for a command that knows nothing of its last turn. */
  readonly conversation: Conversation | null;
}

/**
 * How a command goes on with a conversation. "{session}" in its arguments is the place of `first`
 * in the first turn and of `later` in all others. The id is ours if `first` has "{id}"; otherwise
 * `idPath` says where in the output it is.
 */
export interface Conversation {
  readonly first: readonly string[];
  readonly later: readonly string[];
  readonly idPath: string | null;
  readonly errorPath: string | null;
}

export interface A2aTarget {
  readonly name: string;
  readonly url: string;
  /** At most one of the two is set. */
  readonly tokenEnv: string | null;
  readonly tokenFile: string | null;
  readonly allowHttp: boolean;
  readonly timeout: number;
}

/** Where a path in a config file begins. */
export interface Place {
  readonly folder: string;
  readonly home: string;
}

type File = keyof typeof FILES;

export class Targets {
  readonly #place: Place;
  readonly #say: (line: string) => void;
  readonly #warned = new Set<string>();
  /** Every `token_env` that a file has had since the start. */
  readonly #tokenNames = new Set<string>();

  constructor(folder: string, home: string, say: (line: string) => void) {
    this.#place = { folder, home };
    this.#say = say;
  }

  /** Makes the files that are missing, so that nobody has to guess their names. */
  async prepare(): Promise<void> {
    for (const kind of ["acp", "cli", "a2a", "nodes"] as const) await createPrivate(this.#path(kind), "[]\n");
  }

  async acp(): Promise<AcpTarget[]> {
    return (await this.#entries("acp")).map((item) => acpTarget(item, this.#place)).filter((target) => target !== null);
  }

  async cli(): Promise<CliTarget[]> {
    return (await this.#entries("cli")).map((item) => cliTarget(item, this.#place)).filter((target) => target !== null);
  }

  async a2a(): Promise<A2aTarget[]> {
    const found: A2aTarget[] = [];
    for (const item of await this.#entries("a2a")) {
      const name = nameIn(item);
      if (name === null) continue;
      const target = item.has("token") ? this.#warnOfToken(name) : a2aTarget(item, name);
      if (target !== null) found.push(target);
    }
    return found;
  }

  /** The first `acp:` target with this name, as the file has it now: rights that are taken away stay away. */
  async acpTarget(name: string): Promise<AcpTarget | undefined> {
    return (await this.acp()).find((target) => target.name === name);
  }

  /** The same for a `cli:` target. */
  async cliTarget(name: string): Promise<CliTarget | undefined> {
    return (await this.cli()).find((target) => target.name === name);
  }

  /** The same for an `a2a:` target. */
  async a2aTarget(name: string): Promise<A2aTarget | undefined> {
    return (await this.a2a()).find((target) => target.name === name);
  }

  /**
   * The variables that hold the token of a node or an A2A target. An agent must not get them: it
   * may print its environment. A name stays here also if its entry is gone, or the file is broken
   * for a moment, because the variable is still set.
   */
  async tokenNames(): Promise<ReadonlySet<string>> {
    await Promise.all([this.#entries("a2a"), this.#entries("nodes")]);
    return this.#tokenNames;
  }

  /** Whether nodes.json has an entry with this name. */
  async hasNode(name: string): Promise<boolean> {
    return (await this.#entries("nodes")).some((item) => nameIn(item) === name);
  }

  /** The rows of all targets, in the order of the files. */
  async rows(): Promise<Row[]> {
    await this.prepare();
    const [acp, cli, a2a] = await Promise.all([this.acp(), this.cli(), this.a2a()]);
    return [...acp.map(rowFor("acp")), ...cli.map(rowFor("cli")), ...a2a.map(rowFor("a2a"))];
  }

  /** How many there are. It writes nothing, because anybody may ask for it. */
  async counts(): Promise<{ readonly acp: number; readonly cli: number; readonly a2a: number }> {
    const [acp, cli, a2a] = await Promise.all([this.acp(), this.cli(), this.a2a()]);
    return { acp: acp.length, cli: cli.length, a2a: a2a.length };
  }

  /** The `acp:` or `cli:` target with this id. It writes nothing either. */
  async agent(id: string): Promise<AcpTarget | CliTarget | undefined> {
    const colon = id.indexOf(":");
    const [kind, name] = [id.slice(0, colon), id.slice(colon + 1)];
    const targets = kind === "acp" ? await this.acp() : kind === "cli" ? await this.cli() : [];
    return targets.find((target) => target.name === name);
  }

  #path(file: File): string {
    return join(this.#place.folder, FILES[file]);
  }

  /** The entries of a file as they are, good or bad; none if it cannot be read. */
  async #entries(file: File): Promise<JsonObject[]> {
    const { data } = await readConfig(this.#path(file)); // `paihuo doctor` tells what is wrong with it.
    const entries = isJsonList(data) ? data.filter(isJsonObject) : [];
    const names = file === "a2a" || file === "nodes" ? entries.map((item) => item.get("token_env")) : [];
    for (const name of names) if (typeof name === "string") this.#tokenNames.add(name);
    return entries;
  }

  #warnOfToken(name: string): null {
    if (!this.#warned.has(name)) {
      this.#warned.add(name);
      const what = `a2a target ${pythonRepr(name)}`;
      this.#say(`${what} is ignored: a token does not belong in the file; use token_env or token_file`);
    }
    return null;
  }
}

export function rowFor(kind: string): (target: { readonly name: string }) => Row {
  return ({ name }) => ({ id: `${kind}:${name}`, label: name, agent: kind, agentKey: kind, folder: null, tier: "standard" });
}

function acpTarget(item: JsonObject, place: Place): AcpTarget | null {
  const command = commandIn(item);
  const permission = permissionIn(item);
  if (command === null || permission === null) return null;
  const { name, cmd, args, timeout } = command;
  const words = args.map((word) => commandWord(word, place));
  return { name, cmd: commandWord(cmd, place), args: words, permission, timeout };
}

function cliTarget(item: JsonObject, place: Place): CliTarget | null {
  const command = commandIn(item);
  const extract = item.get("extract");
  if (command === null || typeof extract !== "string" || extractOf(extract) === null) return null;
  const conversation = item.has("resume") ? conversationIn(item, command.args, place) : null;
  if (conversation === null && item.has("resume")) return null;
  const { name, cmd, args, timeout } = command;
  return { name, cmd: cliWord(cmd, place), args: args.map((word) => cliWord(word, place)), extract, timeout, conversation };
}

/** What acp: and cli: targets have in common. Null if something is wrong with it. */
function commandIn(item: JsonObject) {
  const name = nameIn(item);
  const cmd = item.get("cmd");
  const args = item.get("args") ?? [];
  const timeout = timeoutIn(item);
  if (name === null || typeof cmd !== "string" || strip(cmd) === "" || !isTexts(args) || timeout === null) return null;
  return { name, cmd: strip(cmd), args, timeout };
}

/** Null if it is bad. All other arguments are written once, so a later turn has the rights of the first. */
function conversationIn(item: JsonObject, args: readonly string[], place: Place): Conversation | null {
  const first = item.has("new") ? item.get("new") : [];
  const later = item.get("resume");
  if (!isTexts(first) || !isTexts(later)) return null;
  const [idPath, errorPath] = [pathIn(item, "session_id"), pathIn(item, "error")];
  if (idPath === undefined || errorPath === undefined) return null;
  if (!args.includes("{session}") || args.join("\n").split("{session}").length !== 2) return null;
  const isOurs = first.some((word) => word.includes("{id}"));
  if (isOurs === item.has("session_id") || !later.some((word) => word.includes("{id}"))) return null;
  const words = (list: readonly string[]): string[] => list.map((word) => cliWord(word, place));
  return { first: words(first), later: words(later), idPath, errorPath };
}

/** The path of a field, null if none is named, undefined if that is wrong. */
function pathIn(item: JsonObject, name: string): string | null | undefined {
  if (!item.has(name)) return null;
  const extract = extractOf(item.get(name));
  return extract?.kind === "json-field" ? extract.path : undefined;
}

function a2aTarget(item: JsonObject, name: string): A2aTarget | null {
  const url = item.get("url");
  const allowHttp = item.has("allow_http") ? item.get("allow_http") : false;
  const [tokenEnv, tokenFile] = [item.get("token_env") ?? null, item.get("token_file") ?? null];
  const timeout = timeoutIn(item);
  if (typeof url !== "string" || !isHttpUrl(url) || typeof allowHttp !== "boolean" || timeout === null) return null;
  if (!isTextOrNull(tokenEnv) || !isTextOrNull(tokenFile) || (tokenEnv !== null && tokenFile !== null)) return null;
  return { name, url, tokenEnv, tokenFile, allowHttp, timeout };
}

/** Null if the user has not decided about it. */
export function permissionIn(item: JsonObject): AcpTarget["permission"] | null {
  const permission = item.get("permission");
  return permission === "work" || permission === "readonly" ? permission : null;
}

export function nameIn(item: JsonObject): string | null {
  const name = item.get("name");
  return typeof name === "string" && strip(name) !== "" ? strip(name) : null;
}

/** Whole seconds; null if that is bad. 60.0 is no whole number, as in Python. */
export function timeoutIn(item: JsonObject): number | null {
  const value = item.get("timeout") ?? TIMEOUT_SEC;
  return typeof value === "number" && value >= 1 && value <= TIMEOUT_MAX_SEC ? value : null;
}

function isTexts(value: JsonValue | undefined): value is readonly string[] {
  return isJsonList(value) && value.every((item) => typeof item === "string");
}

function isTextOrNull(value: JsonValue): value is string | null {
  return value === null || (typeof value === "string" && strip(value) !== "");
}

/** A word of an acp: target: a program or a text as it is, and a path as an absolute one. */
export function commandWord(word: string, place: Place): string {
  return pathOr(word, place, () => false);
}

/** The same for a cli: target, which may also have the prompt, or the rules for its permissions. */
export function cliWord(word: string, place: Place): string {
  return pathOr(word, place, (raw) => RULE.test(raw) || raw.includes("{prompt}"));
}

function pathOr(word: string, { folder, home }: Place, isNoPath: (raw: string) => boolean): string {
  const raw = strip(word);
  if (raw === "") return raw;
  const expanded = expandUser(raw, home);
  if (expanded.startsWith("/")) return expanded;
  const looksLikePath = /^[.~]/.test(raw) || raw.includes("/") || SCRIPT.test(raw);
  return looksLikePath && !raw.startsWith("@") && !isNoPath(raw) ? resolve(folder, expanded) : raw;
}
