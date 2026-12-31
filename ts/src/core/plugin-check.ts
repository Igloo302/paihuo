/**
 * Tries a plugin for its author, and says what paihuo thinks of it: its manifest, and one session.
 *
 * It needs no key, no plugins.json and no paihuo that runs. What a session leaves behind goes away
 * with a temporary folder.
 */

import { mkdir, mkdtemp, stat } from "node:fs/promises";
import { homedir, tmpdir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";

import { systemClock } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError } from "../os/errors.ts";
import { isJsonList, writeJson } from "../os/json.ts";
import { expandUser, realPath } from "../os/paths.ts";
import { Agents } from "../os/process.ts";
import { removeFolder } from "../os/remove.ts";
import { strip } from "../os/text.ts";
import { targetOfPlugin } from "./acp-jobs.ts";
import { pluginVariables } from "./agent-variables.ts";
import type { VariablesParts } from "./agent-variables.ts";
import { CheckReport } from "./check-report.ts";
import { tryPlugin } from "./checked-session.ts";
import { isSameFile } from "./folders.ts";
import { Logs } from "./logs.ts";
import { FIELDS, isVariable, readManifest, shown } from "./manifest.ts";
import type { Manifest } from "./manifest.ts";
import { pluginFrom } from "./plugins.ts";
import { TIMEOUT_SEC, Targets, commandWord } from "./targets.ts";

export interface CheckQuestion {
  /** That of the plugin. It may be anywhere. */
  readonly folder: string;
  /** Which of its targets to try; null for the first one. */
  readonly target: string | null;
  /** The text for one turn. With null there is none. */
  readonly prompt: string | null;
}

export interface CheckParts {
  /** Of paihuo: a plugin that lies in plugins/ there has to be called like its folder. */
  readonly folder: string;
  /** Of the user; by default as the system says. */
  readonly home?: string;
  /** The variables that a plugin would get some of. */
  readonly environment: VariablesParts["environment"];
  readonly clock?: Clock;
  /** Takes what the check has found, each time one line or some. */
  readonly print: (lines: string) => void;
  /** Takes what paihuo itself has to say, for stderr. */
  readonly say: (line: string) => void;
  /** Aborted if the check has to end early. It still ends the plugin. */
  readonly ending: AbortSignal;
}

/** Whether there is nothing to fix. */
export async function checkPlugin(parts: CheckParts, { folder: named, target, prompt }: CheckQuestion): Promise<boolean> {
  const { print, home = homedir() } = parts;
  const report = new CheckReport(print);
  const folder = resolve(expandUser(named, home));
  const manifest = await checkManifest({ ...parts, home }, folder, report);
  if (manifest !== null) {
    // The user has not decided about a permission yet, so it gets none.
    const plugin = pluginFrom(manifest, { folder, home }, "readonly", TIMEOUT_SEC);
    const name = target ?? plugin.targets[0] ?? "";
    if (!plugin.targets.includes(name)) report.say("FAIL", `plugin.json has no target ${shown(name)}`);
    else await inNewFolder(parts, (place) => tryIn(place, parts, targetOfPlugin(plugin, name, NONE), prompt, report));
  }
  const { failures } = report;
  print(failures > 0 ? `\nNot ready: ${failures} to fix, see FAIL above.` : '\nReady to use. The README says how to enable it, see "Plugins".');
  return failures === 0;
}

const NONE = { model: null, effort: null };

/** Says everything about the manifest. Returns it if it has no problem. */
async function checkManifest(parts: CheckParts & { readonly home: string }, folder: string, report: CheckReport): Promise<Manifest | null> {
  const { environment } = parts;
  const called = basename(folder);
  // Elsewhere the folder may have any name, such as that of a repository.
  const isHere = await isSameFile(dirname(folder), join(parts.folder, "plugins"));
  const { data, manifest, problems } = await readManifest(folder, folder, isHere ? called : null);
  const declared = data.get("env");
  const names = isJsonList(declared) ? declared.filter(isVariable) : [];
  report.hide(names.map((name) => environment[name]));
  for (const problem of problems) report.say("FAIL", problem);
  if (manifest !== null) await tellOf(manifest, folder, parts.home, report);
  for (const field of [...data.keys()].filter((name) => !FIELDS.includes(name)).sort(byCharacters)) {
    report.say("note", `${field} in plugin.json means nothing to this paihuo`);
  }
  if (manifest !== null && called !== manifest.name) report.say("note", `in plugins/ its folder has to be called ${manifest.name}`);
  const given = await pluginVariables({ environment, targets: targetsOf(parts) }, names);
  for (const name of names) {
    if (environment[name] === undefined) report.say("note", `${name} in env is not set here`);
    else if (given[name] === undefined) report.say("note", `${name} in env is one that no plugin ever gets`);
  }
  return manifest;
}

async function tellOf({ name, version, targets, about, args }: Manifest, folder: string, home: string, report: CheckReport): Promise<void> {
  const words = `plugin.json: ${name} ${version}, targets: ${targets.join(", ")}`;
  report.say("ok", about ? `${words}\n${about}` : words);
  for (const value of args) {
    const path = commandWord(value, { folder, home });
    const isMissing = path !== strip(value) && (await stat(path).catch(() => null)) === null;
    if (isMissing) report.say("note", `${writeJson(value)} in args is taken for a path, but there is no ${path}`);
  }
}

/** For the names of the tokens that no plugin gets. */
function targetsOf({ folder, home = homedir(), say }: CheckParts): Targets {
  return new Targets(folder, home, say);
}

/** The order of Python. That of JavaScript puts an emoji before some letters. */
function byCharacters(one: string, other: string): number {
  return Buffer.compare(Buffer.from(one), Buffer.from(other));
}

async function tryIn(place: string, parts: CheckParts, target: ReturnType<typeof targetOfPlugin>, prompt: string | null, report: CheckReport): Promise<void> {
  const { clock = systemClock, environment, say, ending } = parts;
  const folder = join(place, "workspace");
  await mkdir(folder);
  const agents = new Agents(clock);
  try {
    const all = { agents, clock, say, environment, targets: targetsOf(parts), logs: new Logs(place), report };
    await tryPlugin(all, { target, folder }, prompt, ending);
  } finally {
    await agents.endAll(); // None should be left.
  }
}

/** Calls `work` with a folder that nobody else has, and removes it afterwards. */
async function inNewFolder({ say }: CheckParts, work: (folder: string) => Promise<void>): Promise<void> {
  const folder = await realPath(await mkdtemp(join(tmpdir(), "paihuo-check-")));
  try {
    await work(folder);
  } finally {
    await removeFolder(folder).catch((error: unknown) => say(`cannot remove ${folder}: ${describeError(error)}`));
  }
}
