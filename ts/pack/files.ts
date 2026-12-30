/** What a package holds besides Node: paihuo.mjs, and what install.sh puts next to the Python version too. */

import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { Problem } from "./problem.ts";
import type { Packed } from "./tar.ts";

/**
 * - *.example.json: `paihuo setup` makes the first cli-targets.json of one of them, and texts name the others
 * - examples/: the target `acp:mock` of a new installation, and two plugins to begin with
 * - docs/: what is said about a wrong plugin leads there
 * - skills/ and AGENTS.md: for the agents that hand out tasks, or look after paihuo
 *
 * Not install.sh, for it installs the Python version, and not the long README.md: package-readme.md is in its place.
 */
const WANTED = ["*.example.json", "AGENTS.md", "LICENSE", "docs", "examples", "skills"];

export function appFiles(root: string, code: string): Packed[] {
  // Without the right to run it: as a program of its own it would take the Node of the user and not the one next to it.
  const program: Packed = { path: "paihuo.mjs", data: Buffer.from(code), mode: 0o644 };
  const readme: Packed = { path: "README.md", data: readFileSync(join(root, "ts/pack/package-readme.md")), mode: 0o644 };
  return [program, readme, ...repositoryFiles(root)];
}

/** Only what git knows: what somebody has tried out in his folder may have his keys in it. */
export function repositoryFiles(root: string): Packed[] {
  // A hook of git sets variables that would lead it elsewhere.
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => !name.startsWith("GIT_")));
  const args = ["ls-files", "--stage", "--error-unmatch", "-z", "--", ...WANTED.map((path) => `:(glob)${path}`)];
  const { error, status, stdout, stderr } = spawnSync("git", args, { cwd: root, env, encoding: "utf8" });
  if (error !== undefined || status !== 0) throw new Problem(`git cannot say what belongs to ${root}: ${error?.message ?? stderr.trim()}`);
  return stdout.split("\0").filter(Boolean).map((row) => {
    const [, kind = "", path = ""] = /^(\d+) \S+ \d\t(.*)$/s.exec(row) ?? [];
    if (kind !== "100644" && kind !== "100755") throw new Problem(`${path} is no plain file, so it cannot be packed`);
    return { path, data: readFileSync(join(root, path)), mode: kind === "100755" ? 0o755 : 0o644 };
  });
}
