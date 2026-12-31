import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { StartError } from "../src/os/errors.ts";
import { agentEnvironment, readSettings } from "../src/settings.ts";
import { VERSION } from "../src/version.ts";
import { PYTHON, folder } from "./help.ts";
import { httpVectors } from "./http-help.ts";

/** What a variable stands for, or the words with which paihuo refuses to start. */
function read(name: string, value: string | null, what: "port" | "keepDays" | "folders", home = "/nonexistent") {
  try {
    return { found: readSettings(value === null ? {} : { [name]: value }, home)[what], said: null };
  } catch (error) {
    if (!(error instanceof StartError)) throw error;
    return { found: null, said: error.message };
  }
}

test("the conversations of the programs are where they say themselves", () => {
  const found = (env: Record<string, string>) => readSettings(env, "/home/me/").programs;
  const usual = { claude: "/home/me/.claude", codex: "/home/me/.codex" };
  assert.deepEqual(found({}), usual);
  assert.deepEqual(found({ CLAUDE_CONFIG_DIR: "", CODEX_HOME: "" }), usual);
  assert.deepEqual(found({ CLAUDE_CONFIG_DIR: "/a/", CODEX_HOME: "/b/../c" }), { claude: "/a", codex: "/c" });
});

test("the port and the days are those of the Python version, and so is every refusal", () => {
  for (const { value, found, said } of httpVectors.ports) {
    assert.deepEqual(read("PAIHUO_PORT", value, "port"), { found, said });
  }
  for (const { value, found, said } of httpVectors.keep_days) {
    assert.deepEqual(read("PAIHUO_KEEP_DAYS", value, "keepDays"), { found, said });
  }
});

test("folders in which tasks may run", (t) => {
  const home = folder(t);
  for (const name of ["work", "wo rk"]) mkdirSync(join(home, name));
  symlinkSync("work", join(home, "link"));
  writeFileSync(join(home, "file"), "");
  for (const { value, found, said } of httpVectors.folders) {
    const result = read("PAIHUO_FOLDERS", value?.replaceAll("{home}", home) ?? null, "folders", home);
    const here = (text: string): string => text.replaceAll("{home}", home);
    assert.deepEqual(result, { found: found?.map(here) ?? null, said: said === null ? null : here(said) }, String(value));
  }
});

test("of several mistakes the first is the one that Python names", () => {
  const env = { PAIHUO_PORT: "x", PAIHUO_KEEP_DAYS: "y", PAIHUO_FOLDERS: "z" };
  assert.throws(() => readSettings(env, "/"), { message: /^PAIHUO_KEEP_DAYS / });
  assert.throws(() => readSettings({ ...env, PAIHUO_KEEP_DAYS: "1" }, "/"), { message: /^PAIHUO_PORT / });
  assert.throws(() => readSettings({ PAIHUO_FOLDERS: "z" }, "/"), { message: /^PAIHUO_FOLDERS / });
});

test("there is one version", () => {
  const own = JSON.parse(readFileSync(join(import.meta.dirname, "../package.json"), "utf8")) as { version: string };
  assert.deepEqual([VERSION, own.version], [httpVectors.version, httpVectors.version]);
});

test("agents get a locale if there is none, or none that this system knows, as from Python", () => {
  const cases: Record<string, string>[] = [
    ...[{}, { LANG: "C" }, { LC_ALL: "C" }, { LC_ALL: "", LANG: "" }, { LC_CTYPE: "C", LANG: "en_US.UTF-8" }],
    ...[{ LANG: "en_US.UTF-8" }, { LC_ALL: "POSIX" }, { LANG: "POSIX" }, { LC_CTYPE: "", LANG: "C" }],
    // Whoever comes to Linux from a Mac by ssh brings the third one along.
    ...[{ LANG: "xx_YY.UTF-8" }, { LC_CTYPE: "xx", LANG: "en_US.UTF-8" }, { LC_CTYPE: "UTF-8" }, { LC_ALL: "xx" }],
    ...[{ LANG: "en_US.ISO8859-1" }, { LANG: "en_US.utf8" }, { LANG: "C.UTF-8" }],
  ];
  const script = "import json, os; print(json.dumps({k: v for k, v in os.environ.items() if k in ('LC_ALL', 'LC_CTYPE', 'LANG')}))";
  const { PATH, LD_LIBRARY_PATH } = process.env; // The Python of a CI may need the second one.
  for (const env of cases) {
    const done = spawnSync(PYTHON, ["-c", script], { encoding: "utf8", env: { PATH, LD_LIBRARY_PATH, ...env } });
    assert.deepEqual(agentEnvironment(env), JSON.parse(done.stdout), JSON.stringify(env));
  }
});
