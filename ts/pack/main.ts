/** `npm run build`, or `node pack/main.ts`: makes the packages in ts/dist. Nothing is published. */

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { text } from "node:stream/consumers";

import { bundle } from "./bundle.ts";
import { make } from "./make.ts";
import { PLATFORMS, pinnedRelease } from "./node-release.ts";
import type { Platform } from "./node-release.ts";
import { Problem } from "./problem.ts";
import { translated } from "./trace.ts";

const USAGE = `usage: node pack/main.ts [${PLATFORMS.join("] [")}]
       node pack/main.ts bundle              only paihuo.mjs and the package for npm: fetches nothing
       node pack/main.ts where < stderr.log  a trace in paihuo.mjs, with the places in src/`;
const WRONG_USAGE = 2;
const TS = join(import.meta.dirname, "..");
const OUT = join(TS, "dist");
const NODEJS = "https://nodejs.org/dist";

const say = (line: string): void => void process.stderr.write(`${line}\n`);

/** Which archives a command line asks for, or null if it cannot be understood. */
function platformsIn(words: readonly string[]): readonly Platform[] | null {
  if (words.length === 0) return PLATFORMS;
  if (words.length === 1 && words[0] === "bundle") return [];
  const known = PLATFORMS.filter((platform) => words.includes(platform));
  return known.length === words.length ? known : null;
}

async function build(platforms: readonly Platform[]): Promise<void> {
  const mirror = (process.env["PAIHUO_NODE_MIRROR"] || NODEJS).replace(/\/+$/, "");
  const cache = process.env["PAIHUO_NODE_CACHE"] || join(TS, ".cache/node");
  const node = { release: pinnedRelease(), mirror, cache, say };
  await make({ root: join(TS, ".."), out: OUT, made: bundle(TS, process.env), platforms, node });
  say(`done: ${OUT}`);
}

async function main(words: readonly string[]): Promise<void> {
  if (words.length === 1 && words[0] === "where") {
    const map = join(OUT, "paihuo.mjs.map");
    if (!existsSync(map)) throw new Problem(`${map} is missing: \`node pack/main.ts bundle\` makes it`);
    process.stdout.write(translated(await text(process.stdin), readFileSync(map, "utf8")));
    return;
  }
  const platforms = platformsIn(words);
  if (platforms !== null) return build(platforms);
  say(USAGE);
  process.exitCode = WRONG_USAGE;
}

try {
  await main(process.argv.slice(2));
} catch (error) {
  if (!(error instanceof Problem)) throw error;
  say(error.message);
  process.exitCode = 1;
}
