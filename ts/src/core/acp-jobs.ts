/**
 * What a session needs before its agent is started: a target as the config has it at this moment,
 * and a folder. The target is one of acp-targets.json, or one of a plugin; then the session has a
 * few rules more.
 */

import { isTruthy, pythonStr } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import type { NewTask } from "./cli.ts";
import type { Folders } from "./folders.ts";
import type { Entry, Fields } from "./frozen.ts";
import { OPTIONS } from "./manifest.ts";
import type { Option } from "./manifest.ts";
import type { Group } from "./places.ts";
import { isUsable, refusalFor } from "./plugins.ts";
import type { Plugin, Plugins } from "./plugins.ts";
import type { AcpTarget, Targets } from "./targets.ts";

/** The fields of a task that a plugin is told of. Its folder is the one that the plugin is started in. */
const TOLD = ["model", "effort"] as const;
type Options = Readonly<Record<(typeof TOLD)[number], JsonValue | undefined>>;
export type SendOptions = Readonly<Partial<Record<(typeof TOLD)[number], string>>>;

/** A target of a plugin, and what the plugin is told about a session in `_meta.paihuo`. */
export interface PluginTarget extends Plugin {
  readonly told: { readonly target: string; readonly [option: string]: JsonValue };
}
export type SessionTarget = AcpTarget | PluginTarget;

/** What the agent of a session is, and where it works. */
export interface Job {
  readonly target: SessionTarget;
  readonly folder: string;
}

/** A new session: the target is `<kind>:<name>`, and the kind is "acp" or the name of a plugin. */
export interface AcpTask extends NewTask {
  readonly kind: string;
  readonly model: string | null;
  readonly effort: string | null;
}

export interface JobParts {
  readonly targets: Targets;
  readonly plugins: Plugins;
  readonly folders: Folders;
}

export function isOfPlugin(target: SessionTarget): target is PluginTarget {
  return "told" in target;
}

/** Whether a session ends with its first turn, whatever the agent can do. */
export function isOnce(job: Job | null): boolean {
  return job !== null && isOfPlugin(job.target) && job.target.isOnce;
}

/** For a new task, or why it cannot begin. */
export async function jobFor(parts: JobParts, task: AcpTask): Promise<Job | Answer> {
  const { kind, name, model, effort } = task;
  const target = await targetOf(parts, kind, name, { model, effort });
  if (target === undefined) return refusal(400, `unknown ${kind} target`);
  if ("status" in target) return target;
  const named = unusedBy(target).includes("folder") ? null : task.folder;
  const { folder, refusal: refused } = await parts.folders.forTask(named);
  return refused === null ? { target, folder } : refused;
}

/** For the next turn of a session: rights that were taken away since its start stay away. */
export async function targetFor(parts: JobParts, entry: Entry, sent?: SendOptions): Promise<SessionTarget | Answer> {
  const id = pythonStr(entry.get("target") ?? null);
  const [kind = ""] = id.split(":", 1);
  const options = { model: entry.get("model"), effort: entry.get("effort") };
  const target = await targetOf(parts, kind, id.slice(kind.length + 1), options, sent);
  if (target === undefined) return refusal(410, "acp target is gone");
  if ("status" in target) return target;
  return isOfPlugin(target) && target.isOnce ? refusal(400, "acp session cannot send") : target;
}

/** Undefined if there is none with this name. */
async function targetOf({ targets, plugins }: JobParts, kind: string, name: string, options: Options, sent?: SendOptions): Promise<SessionTarget | Answer | undefined> {
  if (kind === "acp") return targets.acpTarget(name);
  const plugin = await plugins.find(kind);
  if (plugin === undefined) return undefined;
  if (!isUsable(plugin)) return refusalFor(plugin);
  return plugin.targets.includes(name) ? targetOfPlugin(plugin, name, options, sent) : undefined;
}

/** `options` is what a task has asked for. The plugin is told what it accepts and its permission. */
export function targetOfPlugin(plugin: Plugin, name: string, options: Options, sent?: SendOptions): PluginTarget {
  const changed = sentOptions(plugin, sent);
  const merged = Object.fromEntries(TOLD.flatMap((option) => {
    const value = option in changed ? changed[option] : plugin.accepts.includes(option) ? options[option] : undefined;
    return isTruthy(value) ? [[option, value]] : [];
  }));
  return { ...plugin, told: { target: name, permission: plugin.permission, ...merged } };
}

/** Options of a /send that this target takes. */
export function sentOptions(target: SessionTarget | Plugin, options?: SendOptions): SendOptions {
  if (options === undefined || !("acceptsOnSend" in target)) return {};
  return Object.fromEntries(TOLD.flatMap((option) => {
    const value = options[option];
    return value !== undefined && target.acceptsOnSend.includes(option) ? [[option, value]] : [];
  }));
}

/** The fields of a task that this target does not use. */
export function unusedBy(target: SessionTarget): readonly Option[] {
  return isOfPlugin(target) ? OPTIONS.filter((option) => !target.accepts.includes(option)) : TOLD;
}

/** What the entry of a new session says about its target. An agent that opens it again needs the options. */
export function entryFor(target: SessionTarget): Fields {
  const { permission } = target;
  if (!isOfPlugin(target)) return { permission };
  const { target: _, permission: __, ...options } = target.told;
  return { permission, ...options, plugin: labelOf(target), ...(target.isOnce ? { multi_turn: false } : {}) };
}

/** The same for each later process of the session. */
export function entryAgain(target: SessionTarget): Fields {
  const { permission } = target;
  return isOfPlugin(target) ? { permission, plugin: labelOf(target) } : { permission };
}

function labelOf({ name, version }: Plugin): string {
  return `${name} ${version}`;
}

/** All sessions of a plugin count, also while it has no limit: it may get one. */
export function groupOf(target: SessionTarget): Group | null {
  return isOfPlugin(target) ? { name: target.name, most: target.concurrent } : null;
}
