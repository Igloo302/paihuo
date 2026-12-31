/** The official Node that goes into the archives: which one, where it comes from, and that it is the right one. */

import { spawnSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { Problem } from "./problem.ts";
import type { Packed } from "./tar.ts";

/** The names of nodejs.org for the systems that paihuo runs on. */
export const PLATFORMS = ["darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64"] as const;
export type Platform = (typeof PLATFORMS)[number];

const FETCH_MS = 15 * 60_000; // 30 MB, also over a slow line.
const UNPACK_MS = 120_000;

export interface NodeRelease {
  /** Such as "v24.24.0". */
  readonly version: string;
  /** The SHA-256 of each file, by its name. */
  readonly sums: ReadonlyMap<string, string>;
}

export interface NodeSource {
  readonly release: NodeRelease;
  /** The address of the folder with all versions, without a "/" at its end. */
  readonly mirror: string;
  /** Where the archives stay between two builds. */
  readonly cache: string;
  readonly say: (line: string) => void;
}

/** SHASUMS256.txt next to this file is that of nodejs.org, unchanged. It alone says which version we take. */
export function pinnedRelease(): NodeRelease {
  return readRelease(readFileSync(join(import.meta.dirname, "SHASUMS256.txt"), "utf8"));
}

export function readRelease(text: string): NodeRelease {
  const rows = [...text.matchAll(/^([0-9a-f]{64}) {2}(\S+)$/gm)].map(([, sum = "", name = ""]) => [name, sum] as const);
  const version = /^node-(v\d+\.\d+\.\d+)-/m.exec(rows.map(([name]) => name).join("\n"))?.[1] ?? "";
  return { version, sums: new Map(rows) };
}

/**
 * The archive of a platform, from the cache or else from the server. Its sum has just been checked, and
 * so this is what has to be used: the file in the cache may be another one a moment later.
 */
export async function nodeArchive({ release, mirror, cache, say }: NodeSource, platform: Platform): Promise<Buffer> {
  const name = `node-${release.version}-${platform}.tar.xz`;
  const wanted = release.sums.get(name);
  if (wanted === undefined) throw new Problem(`there is no sum for ${name}`);
  const path = join(cache, name);
  const kept = readIfThere(path);
  if (kept !== null && sumOf(kept) === wanted) return kept;
  const url = `${mirror}/${release.version}/${name}`;
  say(`fetching ${url}`);
  const data = await fetched(url);
  const sum = sumOf(data);
  if (sum !== wanted) throw new Problem(`${url} has the SHA-256 ${sum}, not ${wanted}`);
  mkdirSync(cache, { recursive: true });
  // In one step: a build that is broken off, or a second one, must not leave half a file here.
  // And nobody can put a link to another file where this one is written: its name cannot be guessed.
  const fresh = `${path}.${randomUUID()}`;
  writeFileSync(fresh, data, { flag: "wx" });
  renameSync(fresh, path);
  return data;
}

/** The program out of such an archive, as it is, and its licence. The rest is npm and documentation. */
export function nodeFiles(archive: Buffer, { version }: NodeRelease, platform: Platform): Packed[] {
  const folder = `node-${version}-${platform}`;
  const temporary = mkdtempSync(join(tmpdir(), "paihuo-pack-")); // Closed to all other users.
  try {
    // GNU tar would not find out by itself how something on its standard input is packed.
    const packed = join(temporary, "node.tar.xz");
    writeFileSync(packed, archive);
    const args = ["-xf", packed, "-C", temporary, `${folder}/bin/node`, `${folder}/LICENSE`];
    const { error, status, stderr } = spawnSync("tar", args, { encoding: "utf8", timeout: UNPACK_MS });
    if (error !== undefined || status !== 0) throw new Problem(`cannot unpack Node for ${platform}: ${error?.message ?? stderr.trim()}`);
    return [
      { path: "node", data: readFileSync(join(temporary, folder, "bin/node")), mode: 0o755 },
      { path: "LICENSE.node", data: readFileSync(join(temporary, folder, "LICENSE")), mode: 0o644 },
    ];
  } finally {
    rmSync(temporary, { recursive: true, force: true });
  }
}

async function fetched(url: string): Promise<Buffer> {
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(FETCH_MS) });
    if (response.ok) return Buffer.from(await response.arrayBuffer());
    throw new Error(`${response.status} ${response.statusText}`.trim());
  } catch (error) {
    // What fetch() says itself is only "fetch failed".
    const { message, cause } = error as Error;
    throw new Problem(`cannot fetch ${url}: ${cause instanceof Error ? cause.message || String(cause) : message}`);
  }
}

function readIfThere(path: string): Buffer | null {
  try {
    return readFileSync(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}

function sumOf(data: Buffer): string {
  return createHash("sha256").update(data).digest("hex");
}
