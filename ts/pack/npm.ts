/** The package for npm, as a folder that `npm publish` takes. */

import { chmodSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

import type { Packed } from "./tar.ts";

/** npm takes these by itself, whatever `files` says. */
const ALWAYS = ["README.md", "LICENSE"];

/** `app` is what appFiles() has found. Nothing is run at the installation, and there is nothing else to install. */
export function npmFiles(root: string, app: readonly Packed[]): Packed[] {
  const own = JSON.parse(readFileSync(join(root, "ts/package.json"), "utf8")) as { version: string; engines: object };
  const names = new Set(app.map(({ path }) => path.replace(/\/.*/s, "")));
  const fields = {
    name: "paihuo",
    version: own.version,
    description: "One local server that hands out tasks to the coding agents on your computer",
    license: "MIT",
    repository: { type: "git", url: "git+https://github.com/Igloo302/paihuo.git", directory: "ts" },
    bin: { paihuo: "paihuo.mjs" },
    files: [...names].filter((name) => !ALWAYS.includes(name)).sort(),
    engines: own.engines,
  };
  const manifest: Packed = { path: "package.json", data: Buffer.from(`${JSON.stringify(fields, null, 2)}\n`), mode: 0o644 };
  // npx starts it as a program.
  return [manifest, ...app.map((file): Packed => (file.path === "paihuo.mjs" ? { ...file, mode: 0o755 } : file))];
}

export function writeFolder(place: string, files: readonly Packed[]): void {
  for (const { path, data, mode } of files) {
    const target = join(place, path);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, data);
    chmodSync(target, mode); // writeFileSync() leaves out what the umask of the user forbids.
  }
}
