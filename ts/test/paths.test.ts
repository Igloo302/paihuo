import assert from "node:assert/strict";
import { homedir, userInfo } from "node:os";
import { test } from "node:test";

import { expandUser } from "../src/os/paths.ts";
import { python } from "./help.ts";

test("~ stands for the folder of the user, as in Python", () => {
  const paths = ["~", "~/", "~/x", "~//x", "~x", "x~", "x/~", "/~", "", " ~", "~.", `~${userInfo().username}/x`];
  const script = `
import json, os, sys
found = []
for os.environ["HOME"] in sys.argv[2:]:
    found.append([os.path.expanduser(path) for path in json.loads(sys.argv[1])])
print(json.dumps(found))`;
  const homes = ["/home/me", "/home/me//", "/", ""];
  const expected = JSON.parse(python(script, JSON.stringify(paths), ...homes)) as string[][];
  assert.deepEqual(homes.map((home) => paths.map((path) => expandUser(path, home))), expected);
  assert.equal(expandUser("~/x"), `${homedir()}/x`);
});
