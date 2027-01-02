import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Folders } from "../src/core/folders.ts";
import type { FolderParts } from "../src/core/folders.ts";
import { realPath } from "../src/os/paths.ts";
import { cliVectors } from "./cli-help.ts";
import { folder, python } from "./help.ts";
import { ROOT } from "./http-help.ts";

const root = process.getuid?.() === 0;
const PAIHUO = `
import importlib.util, json, os, shutil, sys
def load(base, **env):
    os.environ.update(env)
    shutil.copy(os.path.join(${JSON.stringify(ROOT)}, "paihuo.py"), os.path.join(base, "paihuo.py"))
    shutil.copy(os.path.join(${JSON.stringify(ROOT)}, "paihuo_platform.py"), os.path.join(base, "paihuo_platform.py"))
    spec = importlib.util.spec_from_file_location("paihuo_folders", os.path.join(base, "paihuo.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.FOLDER_ROOTS = mod.read_folder_roots()
    return mod
`;

/** A folder of the user with a project, private parts, links, and paihuo in it. */
function home(t: TestContext): string {
  const place = folder(t);
  for (const path of ["code/app/.cache", "code/app2", ".ssh/keys", ".paihuo/logs", "Library/Mail", "chrome/Default", "deep/er"]) {
    fs.mkdirSync(join(place, path), { recursive: true });
  }
  fs.writeFileSync(join(place, "code/notes.txt"), "no folder\n");
  const links = {
    link: "code", "code/keys": "../.ssh", "code/logs": `${place}/.paihuo/logs`, "code/round": "round", "code/one": "two", "code/two": "one",
    "code/up": "../..", "code/gone": "nowhere", "code/app3": "app/../app2/.", "code/ours": `${place}/.paihuo`, browser: "chrome", chain: "link/app3",
  };
  for (const [name, target] of Object.entries(links)) fs.symlinkSync(target, join(place, name));
  return place;
}

/** All kinds of spellings; "$" stands for the folder of the user. */
const SPELLINGS = [
  "$/code/app", "$/code/app/", "~/code/app", " ~/code/app ", "~/code//app/.", "~/code/app/../app", "$/code/app/.cache", "~/link/app", "~/chain",
  "~", "~/", "$", "/", "//", "~/.ssh", "~/.ssh/keys", "~/code/keys", "~/code/keys/keys", "~/Library", "~/Library/Mail", "~/library/mail", "~/LIBRARY",
  "~/.SSH", "~/CODE/APP", "~/code", "~/code/up", "~/code/nope", "~/code/nope/deeper", "~/code/nope/../app", "~/nope/../code/app", "~/code/notes.txt",
  "~/code/notes.txt/x", "~/code/notes.txt/../app", "~/code/round", "~/code/round/x", "~/code/one/x/..", "~/code/gone", "~/code/logs", "~/code/ours",
  "~/.paihuo", "~/.paihuo/logs", "~/.paihuo/nope", "~/.paihuo/workspace", "~/.paihuo/workspace/sub", "~/.paihuo/workspace/nope", "~/.paihuo/workspace/../logs",
  "$/.paihuo/WORKSPACE", "~/chrome", "~/chrome/Default", "~/browser/Default", "~/deep", "/tmp", "/nope", "/nope/x", "$-2", "$/code/app\0", "~/a\0b", "/a\0b",
  "app", "./app", ".", "..", "code/app", " ", "\u3000", "~no-such-user/app", "~\0", "a\0b", `~/code/${"a/".repeat(3000)}`, `~/code/${"\u{1f600}".repeat(3000)}`,
  "x".repeat(5000), "$/code/app\n", "~/code/\u6d3e\u6d3b", "$/../", "/.vol/1/2", "/.nofollow/.vol/1/2", "/.resolve/1$/code/app", "/.volumes/x",
  "/System", "/System/Volumes/Data", "/System/Volumes/Data$/code/app", "/System/Volumes/Data$/.paihuo/logs",
];

test("the same folders are allowed as in Python, however they are written", async (t) => {
  const place = home(t);
  fs.mkdirSync(join(place, ".paihuo/workspace/sub"), { recursive: true });
  const asked = SPELLINGS.map((text) => text.replace("$", place));
  /** `base` is the folder of paihuo as somebody has named it. */
  const cases: { readonly folders: string; readonly env: Record<string, string>; readonly base?: string }[] = [
    { folders: "~", env: {}, base: join(place, "code/ours") },
    { folders: "", env: {} },
    { folders: "~", env: {} },
    { folders: "/", env: { GEMINI_CHROME_PROFILE: join(place, "browser") } },
    { folders: "~/code/app:~/.ssh", env: {} },
    { folders: "~/link", env: {} },
    { folders: "~", env: { GEMINI_CHROME_PROFILE: join(place, "chrome/Default/../nope"), DOUBAO_PROFILE: join(place, "deep/er") } },
    { folders: `${place}/.paihuo/logs:${place}`, env: { DOUBAO_PROFILE: `${place}/chrome/` } },
  ];
  const script = `${PAIHUO}
place, asked, cases = sys.argv[1], *map(json.loads, sys.argv[2:])
out = []
for case in cases:
    for name in ("GEMINI_CHROME_PROFILE", "DOUBAO_PROFILE", "PAIHUO_FOLDERS"):
        os.environ.pop(name, None)
    mod = load(case.get("base", place + "/.paihuo"), HOME=place, PAIHUO_FOLDERS=case["folders"], **case["env"])
    out.append([mod.FOLDER_ROOTS, [mod.agent_folder(folder) for folder in asked]])
print(json.dumps(out))`;
  const all = JSON.parse(python(script, place, JSON.stringify(asked), JSON.stringify(cases))) as [
    string[] | null,
    [string | null, [number, { error: string }] | null][],
  ][];
  const seen = new Set<string>();
  for (const [n, { env, base = join(place, ".paihuo") }] of cases.entries()) {
    const [roots = null, expected = []] = all[n] ?? [];
    const folders = new Folders({ base, home: place, roots, environment: env });
    for (const [index, spelling] of asked.entries()) {
      const { folder: found, refusal } = await folders.forTask(spelling);
      const theirs = expected[index];
      seen.add(theirs?.[0] ? "200" : `${theirs?.[1]?.[0]} ${theirs?.[1]?.[1].error.slice(0, 60)}`);
      const ours = [found, refusal === null ? null : [refusal.status, refusal.body]];
      assert.deepEqual(ours, theirs, JSON.stringify([cases[n], SPELLINGS[index]]).slice(0, 300));
    }
  }
  assert.equal(seen.size, 5, [...seen].join("\n"));
});

test("the path without links is that of Python", async (t) => {
  const place = home(t);
  const names = ["code/app3", "chain", "code/round/a/../b", "code/one", "code/up/..", "nope/./x/..", "code/keys/keys", "../../../../../../..", "", "code/gone/x"];
  const paths = names.map((name) => `${place}/${name}`);
  const found = JSON.parse(python("import json, os, sys; print(json.dumps([os.path.realpath(p) for p in sys.argv[1:]]))", ...paths)) as string[];
  for (const [n, path] of paths.entries()) assert.equal(await realPath(path), found[n], path);
});

describe("the workspace", () => {
  function parts(t: TestContext): FolderParts & { readonly base: string } {
    const place = home(t);
    return { base: join(place, ".paihuo"), home: place, roots: null, environment: {} };
  }

  test("is where a task without a folder runs; it is made when it is needed", async (t) => {
    const own = parts(t);
    const folders = new Folders(own);
    const workspace = join(own.base, "workspace");
    assert.deepEqual(await folders.forTask(null), { folder: workspace, refusal: null });
    assert.equal(fs.statSync(workspace).mode & 0o777, 0o700);
    assert.deepEqual(await folders.forNextTurn(workspace), { folder: workspace, refusal: null });
    assert.deepEqual(await folders.forNextTurn(null), { folder: workspace, refusal: null });
    assert.deepEqual(await folders.forNextTurn(undefined), { folder: workspace, refusal: null });
    assert.deepEqual(await folders.forTask(workspace), { folder: workspace, refusal: null }); // Nobody has to list it.
  });

  test("may be a link, and the real path is written down", async (t) => {
    const own = parts(t);
    fs.symlinkSync(join(own.home, "code/app"), join(own.base, "workspace"));
    assert.deepEqual(await new Folders(own).forTask(null), { folder: join(own.home, "code/app"), refusal: null });
  });

  test("is not needed for a task that names a folder", async (t) => {
    const own = parts(t);
    fs.symlinkSync("nowhere", join(own.base, "workspace"));
    const folders = new Folders(own);
    assert.equal((await folders.forTask("~/code/app")).folder, join(own.home, "code/app"));
    await assert.rejects(folders.forTask(null), /workspace/); // Then it would run in a place that is not there.
  });
});

test("the folder of a session is looked at again for each turn", async (t) => {
  const place = home(t);
  const app = join(place, "code/app");
  const own = { base: join(place, ".paihuo"), home: place, environment: {} };
  assert.equal((await new Folders({ ...own, roots: null }).forNextTurn(app)).folder, app);
  assert.equal((await new Folders({ ...own, roots: [] }).forNextTurn(app)).refusal?.status, 403);
  fs.rmSync(app, { recursive: true });
  const gone = await new Folders({ ...own, roots: null }).forNextTurn(app);
  assert.deepEqual(gone.refusal, { status: 400, body: { error: cliVectors.words.NO_FOLDER } });
  assert.equal((await new Folders({ ...own, roots: null }).forNextTurn(5)).refusal?.status, 400);
});

test("a folder that is named by its number is refused, for it may be ours", { skip: process.platform !== "darwin" }, async (t) => {
  const place = home(t);
  const folders = new Folders({ base: join(place, ".paihuo"), home: place, roots: ["/"], environment: {} });
  for (const name of [".paihuo", ".paihuo/logs", "code/app"]) {
    const { dev, ino } = fs.statSync(join(place, name), { bigint: true });
    const path = `/.vol/${dev}/${ino}`;
    assert.ok(fs.statSync(path).isDirectory());
    const spellings = [path, `/usr/..${path}/.`, `/.nofollow${path}`, `/.resolve/1${path}`];
    for (const spelling of spellings) assert.equal((await folders.forTask(spelling)).refusal?.status, 403, name);
  }
  assert.equal((await folders.forTask("~/code/app")).refusal, null);
});

test("the data volume of a Mac is above our folder too", { skip: process.platform !== "darwin" }, async (t) => {
  const [place, data] = [home(t), "/System/Volumes/Data"];
  const environment = { DOUBAO_PROFILE: join(place, "code/app") };
  const folders = new Folders({ base: join(place, ".paihuo"), home: place, roots: ["/"], environment });
  const above = ["/System", "/System/Volumes", data, data + place, `${data}${place}/.paihuo/logs`, `${data}${place}/code`];
  for (const name of above) assert.equal((await folders.forTask(name)).refusal?.status, 403, name);
  assert.equal((await folders.forTask("/System/Library")).refusal, null);
});

test("the folder that has a link to ours is refused too, if paihuo was started by way of it", async (t) => {
  const place = home(t);
  const folders = new Folders({ base: join(place, "code/ours"), home: place, roots: null, environment: {} });
  assert.equal((await folders.forTask("~/code")).refusal?.status, 403);
  assert.equal((await folders.forTask("~/code/app")).refusal, null);
});

test("a link that nobody may read is refused", { skip: root || process.platform !== "darwin" }, async (t) => {
  const place = home(t);
  fs.lchmodSync(join(place, "code/keys"), 0);
  const folders = new Folders({ base: join(place, ".paihuo"), home: place, roots: null, environment: {} });
  for (const name of ["~/code/keys", "~/code/keys/keys"]) assert.equal((await folders.forTask(name)).refusal?.status, 400, name);
});
