/** plugin.json: what the author of a plugin says about it, and what is wrong with that. docs/plugins.md explains every field. */

import { join } from "node:path";

import { isJsonList, isJsonObject, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { countCharacters, firstCharacters, strip } from "../os/text.ts";
import { isThere, readConfig } from "./config-file.ts";

/** The version of docs/plugins.md. */
const API = 1;
export const FIELDS: readonly string[] = [
  "api", "name", "version", "about", "cmd", "args", "targets", "accepts",
  "accepts_on_send", "models", "efforts", "multi_turn", "concurrent", "env", "files", "tier",
];
/** The fields of a task that a plugin may accept. */
export const OPTIONS = ["folder", "model", "effort"] as const;
export type Option = (typeof OPTIONS)[number];
/** The options that a plugin may also accept on /send. */
export type SendOption = "model" | "effort";
/** One offered model or effort. */
export interface Choice {
  readonly id: string;
  readonly label?: string;
}
export type Choices = { readonly models?: readonly Choice[]; readonly efforts?: readonly Choice[] };
/** The stability tier of a plugin. */
export const TIERS = ["standard", "experimental"] as const;
export type Tier = (typeof TIERS)[number];
/** With these begin the targets of others. */
export const RESERVED: readonly string[] = ["acp", "cli", "a2a", "island", "paihuo"];
const NAME = /^[a-z][a-z0-9-]{0,31}$/;
export const NAME_RULE = "1 to 32 of a-z, 0-9 and -, with a letter first";
const TARGET = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const TARGETS_RULE = "a list of one or more names, all different, each 1 to 64 of A-Z, a-z, 0-9 and . _ - with a letter or a digit first";
const VARIABLE = /^[A-Za-z_][A-Za-z0-9_]*$/;
const NOT_PRINTABLE = /(?! )[\p{C}\p{Z}]/u;
const VERSION_MAX = 40;
const CHOICES_RULE = ` must be a list of {"id": "...", "label": "..."}, each id a text of 1 to ${VERSION_MAX} characters`;
const SHOWN_MAX = 60;

/** One without problems. What the author has left out has its usual value. */
export interface Manifest {
  readonly name: string;
  readonly version: string;
  readonly about: string | null;
  readonly cmd: string;
  readonly args: readonly string[];
  readonly targets: readonly string[];
  readonly accepts: readonly Option[];
  readonly acceptsOnSend: readonly SendOption[];
  readonly choices: Choices;
  /** Whether a session ends with its first turn. */
  readonly isOnce: boolean;
  /** So many sessions at the same time; null for no limit but that for all. */
  readonly concurrent: number | null;
  /** The variables that it needs. */
  readonly env: readonly string[];
  /** Whether it hands back files. */
  readonly files: boolean;
  /** Whether a turn may be waiting_approval (Section 9.1). */
  readonly approval: boolean;
  /** Whether it is a standard or experimental plugin. */
  readonly tier: Tier;
}

export interface Read {
  /** All fields as they are; none if there is no object. */
  readonly data: JsonObject;
  /** Null if there are problems. */
  readonly manifest: Manifest | null;
  /** Everything that is wrong, in words. */
  readonly problems: readonly string[];
}

export function isPluginName(name: JsonValue): name is string {
  return typeof name === "string" && NAME.test(name);
}

export function isVariable(name: JsonValue): name is string {
  return typeof name === "string" && VARIABLE.test(name);
}

/** The manifest in a folder. `called` is the name that the plugin has to have, if that is known. */
export async function readManifest(folder: string, shownAs: string, called: string | null): Promise<Read> {
  const none = (problem: string): Read => ({ data: new Map(), manifest: null, problems: [problem] });
  const path = join(folder, "plugin.json");
  if (!(await isThere(path))) return none(`there is no ${join(shownAs, "plugin.json")}`);
  const { data, problem } = await readConfig(path);
  if (problem !== null) return none(problem);
  return isJsonObject(data) ? checked(data, called) : none("plugin.json has to hold a JSON object");
}

/** Python tells the problems in this order too. */
function checked(data: JsonObject, called: string | null): Read {
  const field = (name: string): JsonValue => fieldIn(data, name);
  const [name, version, about, cmd, targets] = [field("name"), field("version"), field("about"), field("cmd"), field("targets")];
  const accepts = field("accepts");
  const later = isJsonList(accepts) ? OPTIONS.slice(1).filter((option) => accepts.includes(option)) : [];
  const rules: readonly (readonly [isRight: boolean, words: string])[] = [
    [field("api") === API, `api is ${shown(field("api"))}, but this paihuo knows only ${API}`],
    [isPluginName(name), `name must be ${NAME_RULE}`],
    [!RESERVED.some((other) => other === name), `the name ${shown(name)} is reserved`],
    [!isPluginName(name) || called === null || name === called, `the name is ${shown(name)}, but its folder is called ${called}`],
    [isShortText(version), `version must be a text of 1 to ${VERSION_MAX} characters`],
    [about === null || typeof about === "string", "about must be a text"],
    [isText(cmd) && strip(cmd) !== "", "cmd must be the program to start"],
    [isListOf(field("args"), isText), "args must be a list of texts"],
    [isListOf(targets, isTargetName) && areDifferent(targets ?? []), `targets must be ${TARGETS_RULE}`],
    [isListOf(accepts, isOption), `accepts must be a list of names out of ${OPTIONS.join(", ")}`],
    [
      isListOf(field("accepts_on_send"), (value): value is SendOption => later.some((option) => option === value)),
      "accepts_on_send must be a list of model, effort or both, and accepts must have them too",
    ],
    [areChoices(field("models")), `models${CHOICES_RULE}`],
    [areChoices(field("efforts")), `efforts${CHOICES_RULE}`],
    [isFlag(field("multi_turn")), "multi_turn must be true or false"],
    [isCount(field("concurrent")), "concurrent must be a whole number from 1"],
    [isListOf(field("env"), isVariable), "env must be a list of names of environment variables"],
    [isFlag(field("files")), "files must be true or false"],
    [isFlag(field("approval")), "approval must be true or false"],
    [isTier(field("tier")), `tier must be ${TIERS.join(" or ")}`],
  ];
  const problems = rules.filter(([isRight]) => !isRight).map(([, words]) => words);
  return { data, manifest: problems.length === 0 ? manifestFrom(data) : null, problems };
}

/** Of fields that are all right. */
function manifestFrom(data: JsonObject): Manifest {
  const field = <T>(name: string, usual: T): T => (fieldIn(data, name) as T | null) ?? usual;
  const count = fieldIn(data, "concurrent");
  const [models, efforts] = [cleanChoices(fieldIn(data, "models")), cleanChoices(fieldIn(data, "efforts"))];
  const choices: Choices = { ...(models ? { models } : {}), ...(efforts ? { efforts } : {}) };
  return {
    ...{ name: field("name", ""), version: field("version", ""), about: field<string | null>("about", null), cmd: field("cmd", "") },
    ...{ args: field("args", []), targets: field("targets", []), accepts: field("accepts", []) },
    ...{ acceptsOnSend: field("accepts_on_send", []), choices },
    ...{ isOnce: !field("multi_turn", true), concurrent: count === null ? null : Number(count) },
    ...{ env: field("env", []), files: field("files", false), approval: field("approval", false), tier: field<Tier>("tier", "standard") },
  };
}

/** One that is null counts as left out. */
function fieldIn(data: JsonObject, name: string): JsonValue {
  return data.get(name) ?? null;
}

/** A value for a message. */
export function shown(value: JsonValue): string {
  if (isJsonList(value) || isJsonObject(value)) return "not a number or a text";
  return value === null ? "missing" : firstCharacters(writeJson(value), SHOWN_MAX);
}

/** Whether a value can be a program or an argument. */
function isText(value: JsonValue): value is string {
  return typeof value === "string" && !value.includes("\0");
}

function isShortText(value: JsonValue): boolean {
  return typeof value === "string" && strip(value) !== "" && !NOT_PRINTABLE.test(value) && countCharacters(value) <= VERSION_MAX;
}

function isTargetName(value: JsonValue): value is string {
  return typeof value === "string" && TARGET.test(value);
}

function isOption(value: JsonValue): value is Option {
  return OPTIONS.some((option) => option === value);
}

function isFlag(value: JsonValue): boolean {
  return value === null || typeof value === "boolean";
}

function isTier(value: JsonValue): boolean {
  return value === null || TIERS.some((tier) => tier === value);
}

/** 1.0 is no whole number, as in Python. */
function isCount(value: JsonValue): boolean {
  return value === null || ((typeof value === "number" || typeof value === "bigint") && value >= 1);
}

/** Also if it is left out. */
function isListOf<T extends JsonValue>(value: JsonValue, is: (item: JsonValue) => item is T): value is readonly T[] | null {
  return value === null || (isJsonList(value) && value.every(is));
}

function areChoices(value: JsonValue): boolean {
  return isListOf(value, (item): item is JsonObject => {
    if (!isJsonObject(item) || !isShortText(item.get("id") ?? null)) return false;
    const label = item.get("label");
    return label === undefined || label === null || typeof label === "string";
  });
}

function cleanChoices(value: JsonValue): readonly Choice[] | undefined {
  if (!isJsonList(value) || value.length === 0) return undefined;
  return value.filter(isJsonObject).map((item) => {
    const [id, label] = [item.get("id") as string, item.get("label")];
    return typeof label === "string" ? { id, label } : { id };
  });
}

function areDifferent(names: readonly string[]): boolean {
  return names.length > 0 && new Set(names).size === names.length;
}
