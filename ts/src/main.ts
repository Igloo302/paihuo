/**
 * Starts paihuo in a folder: `node main.ts [folder]`, by default the one it is called in. With
 * --check-plugin it starts no paihuo but tries a plugin, see check.ts, and with --version it only
 * says which one it is.
 *
 * What it says on stderr has the words of the Python version, because the `paihuo` command looks
 * for them in stderr.log to explain a start that has failed.
 */

import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, resolve } from "node:path";

import { isCheck } from "./check-arguments.ts";
import { check } from "./check.ts";
import { Core } from "./core/core.ts";
import { Key, keyAuthenticator, keyFile, readOrCreateKey, withoutKey } from "./ingress/admit.ts";
import { routes } from "./ingress/http.ts";
import { HOST, loopbackTransport } from "./ingress/listen.ts";
import { StartError, UnsupportedSystemError, describeError, errorCode } from "./os/errors.ts";
import { LockError, lockFolder } from "./os/lock.ts";
import { NODE_NEEDS, isLookingUp } from "./os/names.ts";
import { agentEnvironment, readSettings } from "./settings.ts";
import { VERSION } from "./version.ts";

/** main.ts, or paihuo.mjs if this is the file that ts/pack makes of all of it. */
const PROGRAM = `node ${basename(import.meta.filename)}`;
const USAGE = `usage: ${PROGRAM} [folder], or ${PROGRAM} --check-plugin <folder> [--target <name>] [--prompt <text>], or ${PROGRAM} --version`;
const WRONG_USAGE = 2;
const PYTHON_SERVER = "paihuo.py";
const SIGNALS = ["SIGTERM", "SIGHUP", "SIGINT"] as const;

/** Never fails: nobody may read stderr any more, or its disk may be full. paihuo goes on. */
function say(line: string): void {
  try {
    process.stderr.write(`${line}\n`);
  } catch {
    // There is nobody left to tell.
  }
}

/** Ends with 0. As long as a name is looked up, Node itself would not end, and with a machine that is off that takes long. */
function leave(): never {
  const nothing = ["/usr/bin/true", "/bin/true"].find((path) => existsSync(path));
  if (isLookingUp() && nothing !== undefined) process.execve?.(nothing, [nothing], {});
  process.exit(0);
}

async function start(folder: string): Promise<void> {
  const environment = agentEnvironment({ ...process.env });
  // Not for the agents, and before anything asks the system for a file or a name.
  for (const [name, value] of Object.entries(NODE_NEEDS)) process.env[name] ??= value;
  const { port, ...settings } = readSettings(process.env, homedir());
  await lockFolder(folder); // Until the end of the process. Nothing is changed before.
  const text = await readOrCreateKey(folder, say);
  const [key, hide] = [new Key(text), withoutKey(text)];
  const sayWithoutKey = (line: string): void => say(hide(line));
  const ownKey = { is: (token: string) => key.is(token), file: keyFile(folder) };
  const core = await Core.prepare({ ...settings, folder, environment, ownKey, say: sayWithoutKey });
  const handler = routes(core, keyAuthenticator(key), sayWithoutKey);
  const server = await loopbackTransport(port, sayWithoutKey).start(handler);
  const end = async (): Promise<void> => {
    server.close();
    await core.stopAgents(); // First: whoever waits for a turn is told how it has ended.
    core.giveUp();
    await server.end();
    await core.end();
    leave();
  };
  let ending: Promise<void> | null = null;
  for (const signal of SIGNALS) process.on(signal, () => (ending ??= end()));
  await core.begin();
  if (ending === null) say(`paihuo listening on http://${HOST}:${server.port}`);
}

/**
 * The folder that a command line asks for, or null if it cannot be understood.
 *
 * The command `paihuo` writes `--instead-of <folder>/paihuo.py`. Before it stops a process it looks for
 * that path in its command line, and so do its versions that know nothing of this server.
 */
function folderIn(words: readonly string[]): string | null {
  const [first = ".", second, ...others] = words;
  if (first === "--instead-of" && second !== undefined && others.length === 0) {
    return basename(second) === PYTHON_SERVER ? dirname(resolve(second)) : null;
  }
  return first === "" || first.startsWith("-") || second !== undefined ? null : resolve(first);
}

/** Why it does not start. Of a mistake of ours it says where. */
function reasonOf(error: unknown): string {
  const isKnown = [StartError, LockError, UnsupportedSystemError].some((kind) => error instanceof kind);
  if (isKnown && error instanceof Error) return error.message;
  const isOurs = error instanceof Error && errorCode(error) === "";
  return `paihuo cannot start: ${isOurs ? error.stack : describeError(error)}`;
}

process.stderr.on("error", () => undefined);
const words = process.argv.slice(2);
if (isCheck(words)) process.exit(await check(words, SIGNALS, say));
if (words.length === 1 && words[0] === "--version") {
  process.stdout.write(`paihuo ${VERSION} (Node ${process.version}, ${process.platform}-${process.arch})\n`);
  process.exit(0);
}
const folder = folderIn(words);
if (folder === null) {
  // A mistake in typing must not start a server, and so make a new folder of paihuo.
  say(USAGE);
  process.exit(WRONG_USAGE);
}
try {
  await start(folder);
} catch (error) {
  say(reasonOf(error));
  process.exit(1);
}
