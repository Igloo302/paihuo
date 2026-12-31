/** What the tests of pack/ need: the one file, made once, and a server with stand-ins for the archives of nodejs.org. */

import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { homedir, userInfo } from "node:os";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { bundle } from "../pack/bundle.ts";
import type { Bundle } from "../pack/bundle.ts";
import { findEsbuild } from "../pack/esbuild.ts";
import { readRelease } from "../pack/node-release.ts";
import type { NodeSource, Platform } from "../pack/node-release.ts";
import { folder, until } from "./help.ts";
import { ROOT, freePort } from "./http-help.ts";

export const TS = join(import.meta.dirname, "..");
/** Why a test cannot run here, or false. One that is there but wrong fails instead, and says why. */
export const WITHOUT_ESBUILD = findEsbuild(TS, process.env) === null && "needs esbuild: run `npm install` in ts/, or name it in PAIHUO_ESBUILD";
export const WITHOUT_XZ = spawnSync("xz", ["--version"]).status !== 0 && "needs the program xz";

let made: Bundle | null = null;
export function madeBundle(): Bundle {
  return (made ??= bundle(TS, process.env));
}

export function sha256(data: Buffer): string {
  return createHash("sha256").update(data).digest("hex");
}

/** All files below a folder, by their paths from there. */
export function filesIn(place: string): string[] {
  const entries = readdirSync(place, { recursive: true, withFileTypes: true }).filter((entry) => !entry.isDirectory());
  return entries.map((entry) => join(entry.parentPath, entry.name).slice(place.length + 1)).sort();
}

/** The paths of this computer that say something about it. */
const OURS = [ROOT, homedir(), userInfo().homedir];
/** The folders that these tests and pack/ make for a moment, wherever that is. */
const TEMPORARY = /paihuo-(?:ts|pack)-\w{6}/g;

/**
 * Those of the paths that a text names, or something below them. One like /tmp, /root or /app says nothing
 * about a computer, and a text may have it for reasons of its own.
 */
export function privateIn(text: string, paths: readonly string[] = OURS): string[] {
  const telling = paths.filter((path) => /^\/[^/]+\/./.test(path));
  const found = telling.filter((path) => text.split(path).slice(1).some((after) => !/^[\w-]/.test(after)));
  return [...found, ...(text.match(TEMPORARY) ?? [])];
}

export interface Shop extends NodeSource {
  /** The paths that somebody has asked for. */
  readonly asked: string[];
  /** What it has. A test may put something else there. */
  readonly goods: Map<string, Buffer>;
}

const VERSION = "v24.99.0";

/** An archive like those of nodejs.org. Its `node` is a script that starts the Node of this test. */
function standIn(place: string, platform: Platform): [string, Buffer] {
  const name = `node-${VERSION}-${platform}`;
  mkdirSync(join(place, name, "bin"), { recursive: true });
  writeFileSync(join(place, name, "bin/node"), `#!/bin/sh\nexec '${process.execPath}' "$@"\n`, { mode: 0o755 });
  writeFileSync(join(place, name, "LICENSE"), `The licence of Node for ${platform}.\n`);
  writeFileSync(join(place, name, "README.md"), "Nobody needs it.\n");
  const done = spawnSync("tar", ["-cJf", `${name}.tar.xz`, name], { cwd: place, encoding: "utf8" });
  if (done.status !== 0) throw new Error(`tar: ${done.error ?? done.stderr}`);
  return [`${name}.tar.xz`, readFileSync(join(place, `${name}.tar.xz`))];
}

/** Instead of one, for a test that unpacks nothing: on Linux, tar needs the program xz to make one. */
export function onlyBytes(_place: string, platform: Platform): [string, Buffer] {
  return [`node-${VERSION}-${platform}.tar.xz`, Buffer.from(`Node for ${platform}`)];
}

/** A server on this machine that has them, and the list of their sums. */
export async function shop(t: TestContext, platforms: readonly Platform[], archive = standIn): Promise<Shop> {
  const place = folder(t);
  const goods = new Map(platforms.map((platform) => archive(place, platform)));
  const release = readRelease([...goods].map(([name, data]) => `${sha256(data)}  ${name}\n`).join(""));
  const asked: string[] = [];
  const server = createServer((request, response) => {
    const { url = "" } = request;
    asked.push(url);
    const data = goods.get(url.slice(`/dist/${VERSION}/`.length));
    response.writeHead(data === undefined ? 404 : 200).end(data);
  });
  const port = await freePort();
  server.listen(port, "127.0.0.1");
  t.after(() => server.close());
  await until("the stand-in for nodejs.org listens", () => server.listening);
  return { release, mirror: `http://127.0.0.1:${port}/dist`, cache: join(place, "cache"), asked, goods, say: () => undefined };
}
