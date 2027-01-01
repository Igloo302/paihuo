/**
 * Plugins: a plugin is a folder with a program that speaks ACP, and a manifest that says what it
 * offers. Its sessions are those of ACP targets with a few rules more, see acp-jobs.ts.
 *
 * plugins.json lists the plugins that the user trusts. Nothing else in plugins/ is ever started.
 */

import { join } from "node:path";

import { createPrivate } from "../os/files.ts";
import { isJsonList, isJsonObject } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { strip } from "../os/text.ts";
import type { Answer } from "./answer.ts";
import { isThere, readConfig } from "./config-file.ts";
import { NAME_RULE, isPluginName, readManifest } from "./manifest.ts";
import type { Choice, Choices, Manifest } from "./manifest.ts";
import type { Row } from "./session.ts";
import { TIMEOUT_MAX_SEC, commandWord, nameIn, permissionIn, rowFor, timeoutIn } from "./targets.ts";
import type { AcpTarget, Place } from "./targets.ts";

const FILE = "plugins.json";
const EXPERIMENTAL_BEFORE_TIERS = ["grokbot", "gemini", "doubao"] as const;
const EXPERIMENTAL_OFF_VALUES = new Set(["0", "false", "no", "off", "none"]);
const EXPERIMENTAL_ON_VALUES = new Set(["1", "true", "yes", "on", "all"]);
export const EXPERIMENTAL_OFF = "disabled by PAIHUO_EXPERIMENTAL";

type Environment = Readonly<Record<string, string | undefined>>;

/** true for all, or the names that PAIHUO_EXPERIMENTAL switches on. */
function experimentalEnv(environment: Environment): true | ReadonlySet<string> {
  const raw = strip(environment["PAIHUO_EXPERIMENTAL"] ?? "").toLowerCase();
  if (EXPERIMENTAL_OFF_VALUES.has(raw)) return new Set();
  const names = new Set(raw.split(",").map(strip).filter(Boolean));
  return EXPERIMENTAL_ON_VALUES.has(raw) || names.size === 0 ? true : names;
}

export function isExperimentalEnabled(environment: Environment, kind: string): boolean {
  const enabled = experimentalEnv(environment);
  return enabled === true || enabled.has(kind);
}

/** One that can be used: what its manifest says, and what the user has decided. */
export interface Plugin extends AcpTarget, Omit<Manifest, "about"> {}
/** One that cannot, and why. */
export interface BadPlugin {
  readonly name: string;
  readonly problem: string;
}
export type Listed = Plugin | BadPlugin;

export class Plugins {
  readonly #folder: string;
  readonly #home: string;
  readonly #say: (line: string) => void;
  readonly #environment: Environment;
  /** What was last told about the list itself. */
  #told: string | null = null;
  /** The unknown names in PAIHUO_EXPERIMENTAL that stderr was last told about. */
  #warnedEnv: string | null = null;

  constructor(folder: string, home: string, say: (line: string) => void, environment: Environment = {}) {
    this.#folder = folder;
    this.#home = home;
    this.#say = say;
    this.#environment = environment;
  }

  get problem(): string | null {
    return this.#told;
  }

  isEnabled(kind: string): boolean {
    return isExperimentalEnabled(this.#environment, kind);
  }

  /** The same as all(). It makes the list if it is missing, so that nobody has to guess its name. */
  async prepare(): Promise<readonly Listed[]> {
    await createPrivate(join(this.#folder, FILE), "[]\n");
    return this.all();
  }

  /** Every plugin in the list, in its order. What is wrong with the list itself is told once. */
  async all(): Promise<readonly Listed[]> {
    const path = join(this.#folder, FILE);
    if (!(await isThere(path))) return [];
    const { data, problem: unreadable } = await readConfig(path);
    const entries = isJsonList(data) ? data.map((entry) => ({ entry, name: isJsonObject(entry) ? nameIn(entry) : null })) : [];
    const isNoList = unreadable === null && !isJsonList(data);
    const nameless = entries.some(({ name }) => name === null) ? `every entry in ${FILE} needs a "name"` : null;
    const listProblem = isNoList ? `${FILE} has to hold a list` : (unreadable ?? nameless);
    this.#tell(listProblem);
    const found = new Map<string, readonly JsonObject[]>();
    for (const { entry, name } of entries) if (name !== null && isJsonObject(entry)) found.set(name, [...(found.get(name) ?? []), entry]);
    const listed = await Promise.all([...found].map(([name, [entry, ...others]]) => {
      // Which of the two permissions counts would be a guess.
      return entry === undefined || others.length > 0 ? { name, problem: `${FILE} lists it twice` } : this.#listed(name, entry);
    }));
    if (listProblem === null) this.#warnUnknownExperimental(found.keys());
    return listed;
  }

  async find(name: string): Promise<Listed | undefined> {
    return (await this.all()).find((plugin) => plugin.name === name);
  }

  /** How many targets they have. It writes nothing, because anybody may ask for it. */
  async count(): Promise<number> {
    return rowsOfPlugins(await this.all()).length;
  }

  #tell(problem: string | null): void {
    if (problem !== null && problem !== this.#told) this.#say(problem);
    this.#told = problem;
  }

  #warnUnknownExperimental(names: Iterable<string>): void {
    const enabled = experimentalEnv(this.#environment);
    if (enabled === true) return;
    const known = new Set<string>([...EXPERIMENTAL_BEFORE_TIERS, ...names]);
    const unknown = [...enabled].filter((name) => !known.has(name)).toSorted();
    const key = unknown.join(", ");
    if (unknown.length > 0 && this.#warnedEnv !== key) {
      this.#warnedEnv = key;
      this.#say(`PAIHUO_EXPERIMENTAL ignored unknown target(s): ${key}`);
    }
  }

  async #listed(name: string, entry: JsonObject): Promise<Listed> {
    const [permission, timeout] = [permissionIn(entry), timeoutIn(entry)];
    const folder = join(this.#folder, "plugins", name);
    const { data, manifest, problems } = isPluginName(name)
      ? await readManifest(folder, `plugins/${name}`, name)
      : { data: new Map<string, JsonValue>(), manifest: null, problems: [`name in ${FILE} must be ${NAME_RULE}`] };
    if (data.get("tier") === "experimental" && !this.isEnabled(name)) {
      return { name, problem: EXPERIMENTAL_OFF };
    }
    if (manifest !== null && permission !== null && timeout !== null) {
      return pluginFrom(manifest, { folder, home: this.#home }, permission, timeout);
    }
    const decided = [
      ...(permission === null ? [`permission in ${FILE} must be work or readonly`] : []),
      ...(timeout === null ? [`timeout in ${FILE} must be a whole number of seconds from 1 to ${TIMEOUT_MAX_SEC}`] : []),
    ];
    return { name, problem: [...decided, ...problems].join("; ") };
  }
}

/** `place.folder` is that of the plugin: there its paths begin. */
export function pluginFrom({ about: _, ...manifest }: Manifest, place: Place, permission: Plugin["permission"], timeout: number): Plugin {
  const word = (raw: string): string => commandWord(raw, place);
  return { ...manifest, cmd: word(manifest.cmd), args: manifest.args.map(word), permission, timeout };
}

export function isUsable(plugin: Listed): plugin is Plugin {
  return !("problem" in plugin);
}

/** Why a plugin cannot be used. */
export function refusalFor({ problem }: BadPlugin): Answer {
  return { status: 400, body: { error: "plugin cannot be used", stderr: problem } };
}

function choiceWritable(choice: Choice): Writable {
  return choice.label === undefined ? { id: choice.id } : { id: choice.id, label: choice.label };
}

function choicesWritable(choices: Choices): { readonly [name: string]: Writable | undefined } {
  return {
    ...(choices.models !== undefined ? { models: choices.models.map(choiceWritable) } : {}),
    ...(choices.efforts !== undefined ? { efforts: choices.efforts.map(choiceWritable) } : {}),
  };
}

export function rowsOfPlugins(plugins: readonly Listed[]): Row[] {
  return plugins.filter(isUsable).flatMap(({ name, targets, tier, choices }) =>
    targets.map((target) => ({ ...rowFor(name, tier)({ name: target }), ...choicesWritable(choices) })),
  );
}

/** By their names "ok", or what is wrong with them. */
export function statesOf(plugins: readonly Listed[]): ReadonlyMap<string, string> {
  return new Map(plugins.map((plugin) => [plugin.name, isUsable(plugin) ? "ok" : plugin.problem]));
}
