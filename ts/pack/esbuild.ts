/** esbuild, the tool that makes one file of src/. Another version may write other bytes, so only the pinned one will do. */

import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { Problem } from "./problem.ts";

export type Environment = Readonly<Record<string, string | undefined>>;

/** The program that PAIHUO_ESBUILD names, or that of `npm install` in `ts`; null if there is neither. */
export function findEsbuild(ts: string, env: Environment): string | null {
  const installed = join(ts, "node_modules/esbuild/bin/esbuild");
  return env["PAIHUO_ESBUILD"] || (existsSync(installed) ? installed : null);
}

/** The same, once it has said that it is the right version. PAIHUO_ESBUILD_VERSION allows another one. */
export function checkedEsbuild(ts: string, env: Environment): string {
  const pinned = pinnedVersion(ts);
  const program = findEsbuild(ts, env);
  if (program === null) {
    throw new Problem(`esbuild ${pinned} is missing: run \`npm install\` in ${ts}, or name the program in PAIHUO_ESBUILD`);
  }
  const { error, status, stdout, stderr } = spawnSync(program, ["--version"], { encoding: "utf8", timeout: 30_000 });
  if (error !== undefined || status !== 0) throw new Problem(`cannot run ${program}: ${error?.message ?? stderr.trim()}`);
  const version = stdout.trim();
  if (version !== (env["PAIHUO_ESBUILD_VERSION"] || pinned)) {
    const why = "it may write other bytes than everybody else's";
    throw new Problem(`${program} is esbuild ${version}, not the pinned ${pinned}: ${why}. To take it all the same, set PAIHUO_ESBUILD_VERSION=${version}`);
  }
  return program;
}

function pinnedVersion(ts: string): string {
  const { devDependencies } = JSON.parse(readFileSync(join(ts, "package.json"), "utf8")) as { devDependencies: { esbuild: string } };
  return devDependencies.esbuild;
}
