/** Writes all that a release has into one folder. */

import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

import type { Bundle } from "./bundle.ts";
import { appFiles } from "./files.ts";
import { nodeArchive, nodeFiles } from "./node-release.ts";
import type { NodeSource, Platform } from "./node-release.ts";
import { npmFiles, writeFolder } from "./npm.ts";
import { Problem } from "./problem.ts";
import { tar } from "./tar.ts";
import type { Packed } from "./tar.ts";

/** The folder in each archive. */
const FOLDER = "paihuo";
const XZ_MS = 15 * 60_000;
const UNKNOWN_SYSTEM = 255; // In the head of a .gz.

export interface Order {
  /** The repository. */
  readonly root: string;
  /** What is in it is deleted: a file of an old build must not get into a release. */
  readonly out: string;
  readonly made: Bundle;
  /** Those that get an archive. Without any, there is nothing to fetch. */
  readonly platforms: readonly Platform[];
  readonly node: NodeSource;
}

export async function make({ root, out, made, platforms, node }: Order): Promise<void> {
  const app = appFiles(root, made.code);
  // Everything that somebody else has to give comes first. Without it the last build stays.
  const fetched = new Map<Platform, Buffer>();
  for (const platform of platforms) fetched.set(platform, await nodeArchive(node, platform));
  rmSync(out, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });
  const write = (name: string, data: string | Uint8Array): void => writeFileSync(join(out, name), data);
  write("paihuo.mjs", made.code);
  write("paihuo.mjs.map", made.map);
  writeFolder(join(out, "npm"), npmFiles(root, app));
  if (fetched.size === 0) return;
  const runtime = `${node.release.version}\n`;
  write("RUNTIME", runtime);
  const names = ["paihuo.mjs", "paihuo.mjs.map", "RUNTIME"];
  for (const [platform, archive] of fetched) {
    node.say(`packing ${platform}`);
    const program = nodeFiles(archive, node.release, platform);
    const files: Packed[] = [...app, ...program, { path: "RUNTIME", data: Buffer.from(runtime), mode: 0o644 }];
    names.push(...pack(out, `paihuo-${platform}`, files));
  }
  write("SHA256SUMS", names.toSorted().map((name) => `${sum(join(out, name))}  ${name}\n`).join(""));
}

/** Writes both archives and returns their names. */
function pack(out: string, name: string, files: readonly Packed[]): string[] {
  const plain = tar(files.map((file) => ({ ...file, path: `${FOLDER}/${file.path}` })));
  const packed = gzipSync(plain, { level: 9 });
  packed[9] = UNKNOWN_SYSTEM; // Node writes down whether it runs on a Mac.
  writeFileSync(join(out, `${name}.tar.gz`), packed);
  writeFileSync(join(out, `${name}.tar.xz`), xz(plain));
  return [`${name}.tar.gz`, `${name}.tar.xz`];
}

/** Node cannot write it by itself. */
function xz(data: Buffer): Buffer {
  // With more threads it writes other bytes. Its variables, such as XZ_OPT, would change them too.
  const env = { PATH: process.env["PATH"] };
  const { error, status, stdout, stderr } = spawnSync("xz", ["-9", "--threads=1"], { env, input: data, maxBuffer: Infinity, timeout: XZ_MS });
  if (error !== undefined || status !== 0) {
    throw new Problem(`cannot pack with xz (on a Mac: \`brew install xz\`): ${error?.message ?? stderr.toString().trim()}`);
  }
  return stdout;
}

function sum(path: string): string {
  return createHash("sha256").update(readFileSync(path)).digest("hex");
}
