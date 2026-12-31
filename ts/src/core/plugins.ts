/**
 * Plugins: a plugin is a folder with a program that speaks ACP, and a manifest that says what it
 * offers. Its sessions are those of ACP targets with a few rules more, see acp-jobs.ts.
 *
 * plugins.json lists the plugins that the user trusts. Nothing else in plugins/ is ever started.
 */

import { join } from "node:path";

import { createPrivate } from "../os/files.ts";
import { isJsonList, isJsonObject } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import type { Answer } from "./answer.ts";
import { isThere, readConfig } from "./config-file.ts";
import { NAME_RULE, isPluginName, readManifest } from "./manifest.ts";
import type { Manifest } from "./manifest.ts";
import type { Row } from "./session.ts";
import { TIMEOUT_MAX_SEC, commandWord, nameIn, permissionIn, rowFor, timeoutIn } from "./targets.ts";
import type { AcpTarget, Place } from "./targets.ts";

const FILE = "plugins.json";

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
  /** What was last told about the list itself. */
  #told: string | null = null;

  constructor(folder: string, home: string, say: (line: string) => void) {
    this.#folder = folder;
    this.#home = home;
    this.#say = say;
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
    this.#tell(isNoList ? `${FILE} has to hold a list` : (unreadable ?? nameless));
    const found = new Map<string, readonly JsonObject[]>();
    for (const { entry, name } of entries) if (name !== null && isJsonObject(entry)) found.set(name, [...(found.get(name) ?? []), entry]);
    return Promise.all([...found].map(([name, [entry, ...others]]) => {
      // Which of the two permissions counts would be a guess.
      return entry === undefined || others.length > 0 ? { name, problem: `${FILE} lists it twice` } : this.#listed(name, entry);
    }));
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

  async #listed(name: string, entry: JsonObject): Promise<Listed> {
    const [permission, timeout] = [permissionIn(entry), timeoutIn(entry)];
    const folder = join(this.#folder, "plugins", name);
    const { manifest, problems } = isPluginName(name)
      ? await readManifest(folder, `plugins/${name}`, name)
      : { manifest: null, problems: [`name in ${FILE} must be ${NAME_RULE}`] };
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

export function rowsOfPlugins(plugins: readonly Listed[]): Row[] {
  return plugins.filter(isUsable).flatMap(({ name, targets }) => targets.map((target) => rowFor(name)({ name: target })));
}

/** By their names "ok", or what is wrong with them. */
export function statesOf(plugins: readonly Listed[]): ReadonlyMap<string, string> {
  return new Map(plugins.map((plugin) => [plugin.name, isUsable(plugin) ? "ok" : plugin.problem]));
}
