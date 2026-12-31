/**
 * Makes paihuo.mjs, the whole program in one file, and the map from its lines to those of src/.
 *
 * It is not minified: a user can read it, and the names in a trace are ours. The same src/ gives the
 * same bytes on every computer, so anybody can check a release against the repository.
 */

import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { checkedEsbuild } from "./esbuild.ts";
import type { Environment } from "./esbuild.ts";
import { Problem } from "./problem.ts";

/** The oldest Node that ts/package.json allows. */
const TARGET = "node22.18";
const LIMIT_MS = 120_000;
const ENTRY = "src/main.ts";

export interface Bundle {
  /** What is in paihuo.mjs. */
  readonly code: string;
  /** What is in paihuo.mjs.map. It is for ourselves, see trace.ts, and in no package. */
  readonly map: string;
}

/** `ts` is this folder of the repository, or of a copy of it. */
export function bundle(ts: string, env: Environment): Bundle {
  const program = checkedEsbuild(ts, env);
  const temporary = mkdtempSync(join(tmpdir(), "paihuo-pack-"));
  try {
    const out = join(temporary, "paihuo.mjs");
    write(program, ts, out, env);
    return { code: readFileSync(out, "utf8"), map: withPlainPaths(readFileSync(`${out}.map`, "utf8")) };
  } finally {
    rmSync(temporary, { recursive: true, force: true });
  }
}

function write(program: string, ts: string, out: string, env: Environment): void {
  const options = [
    "--bundle", "--platform=node", "--format=esm", `--target=${TARGET}`, "--charset=utf8", "--legal-comments=none",
    "--sourcemap=external", "--sources-content=false", "--tsconfig=tsconfig.json", "--log-level=warning", "--color=false",
  ];
  const args = [ENTRY, ...options, `--banner:js=${head(ts)}`, `--outfile=${out}`];
  // Nothing else of the environment may have a say in what is made.
  const own = { PATH: env["PATH"] };
  const { error, status, stderr } = spawnSync(program, args, { cwd: ts, env: own, encoding: "utf8", timeout: LIMIT_MS });
  // A warning is a mistake too: nobody would read it.
  if (error !== undefined || status !== 0 || stderr !== "") throw new Problem(`esbuild: ${error?.message ?? stderr.trim()}`);
}

/** The first lines. The very first one is for npx, which starts the file as a program. */
function head(ts: string): string {
  const { version } = JSON.parse(readFileSync(join(ts, "package.json"), "utf8")) as { version: string };
  const licence = readFileSync(join(ts, "../LICENSE"), "utf8").trimEnd();
  const source = "Made by ts/pack from ts/src of https://github.com/Igloo302/paihuo, where the comments are.";
  const lines = [`paihuo ${version}`, "", source, "", ...licence.split("\n")];
  return ["#!/usr/bin/env node", "/*!", ...lines.map((line) => ` * ${line}`.trimEnd()), " */"].join("\n");
}

/** esbuild names the sources from the folder that it writes to. Here all of them begin with src/. */
function withPlainPaths(map: string): string {
  const { sources, ...rest } = JSON.parse(map) as { sources: string[] };
  const before = sources.find((path) => path.endsWith(`/${ENTRY}`))?.slice(0, -ENTRY.length) ?? "";
  const plain = sources.map((path) => (path.startsWith(before) ? path.slice(before.length) : path));
  const strange = plain.find((path) => !path.startsWith("src/"));
  if (strange !== undefined) throw new Problem(`${strange} is not in src/, so it does not belong into paihuo.mjs`);
  return `${JSON.stringify({ ...rest, sources: plain })}\n`;
}
