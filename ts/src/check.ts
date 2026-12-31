/** `node main.ts --check-plugin <folder>`: tries a plugin for its author, in the folder of paihuo that it is called in. */

import { readLine } from "./check-arguments.ts";
import { checkPlugin } from "./core/plugin-check.ts";
import type { CheckQuestion } from "./core/plugin-check.ts";
import { describeError, errorCode, traceOf } from "./os/errors.ts";
import { agentEnvironment } from "./settings.ts";

/** Returns the code to exit with. `signals` are those that end the check, but not before the plugin. */
export async function check(words: readonly string[], signals: readonly NodeJS.Signals[], say: (line: string) => void): Promise<0 | 1> {
  const line = readLine(words);
  process.stdout.on("error", () => undefined); // Nobody may read it any more. The plugin has to end all the same.
  const isFine = "asked" in line ? await tried(line.asked, signals, say) : "shown" in line;
  if ("refusal" in line) say(line.refusal);
  if ("shown" in line) process.stdout.write(line.shown);
  await new Promise<void>((resolve) => void process.stdout.write("", () => resolve())); // A pipe may not have taken all of it yet.
  return isFine ? 0 : 1;
}

async function tried(asked: CheckQuestion, signals: readonly NodeJS.Signals[], say: (line: string) => void): Promise<boolean> {
  const ending = new AbortController();
  // Until the end: a window that is closed can send two.
  for (const signal of signals) process.on(signal, () => ending.abort());
  const print = (lines: string): void => void process.stdout.write(`${lines}\n`);
  const environment = agentEnvironment(process.env);
  try {
    return await checkPlugin({ folder: process.cwd(), environment, print, say, ending: ending.signal }, asked);
  } catch (error) {
    say(`cannot check the plugin: ${errorCode(error) === "" ? traceOf(error) : describeError(error)}`); // Such as a full disk.
    return false;
  }
}
