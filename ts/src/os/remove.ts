/**
 * Deletes files and folders, and never anything else.
 *
 * What an agent has left behind may still work in its folder while it is deleted, and may put a
 * link in the place of a folder there. So each folder is opened, and what is in it is deleted by
 * way of the open folder and not of its name. On Linux that is exact. A Mac looks for the name
 * again within each call, as it does for its own `rm`; Node has nothing better there.
 */

import { constants } from "node:fs";
import { chmod, lstat, open, readdir, rmdir, stat, unlink } from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";
import { dirname } from "node:path";

import { errorCode, unlessGone } from "./errors.ts";

const OWNER_ALL = 0o700;
const { O_DIRECTORY, O_NOFOLLOW, O_RDONLY } = constants;

/** On Linux, a name may be bytes that are no UTF-8. */
type Path = string | Buffer;

/** Without a trailing slash: with one, POSIX tools follow a link as if it were a folder. */
function withoutTrailingSlashes(path: string): string | null {
  let found = path;
  while (found.length > 1 && found.endsWith("/")) found = found.slice(0, -1);
  if (found === "" || found === "/") return null;
  return found;
}

/** Deletes a file. One that is gone already is no error. */
export async function removeFile(path: Path): Promise<void> {
  await unlessGone(unlink(path));
}

/**
 * Deletes a folder with all that is in it. One that is a link, or in a folder that is one, stays:
 * the user keeps it elsewhere. Links in it are deleted, and what is behind them stays.
 */
export async function removeFolder(path: string): Promise<void> {
  const root = withoutTrailingSlashes(path);
  if (root === null) return;
  if ((await isLink(root)) || (await isLink(dirname(root)))) return;
  await removeTree(root);
}

async function removeTree(path: Path): Promise<void> {
  const folder = await unlessGone(openFolder(path));
  if (folder === undefined) return;
  try {
    const inside = await wayInto(folder, path);
    // Folders may be read-only, such as those of an unpacked archive.
    if (((await folder.stat()).mode & OWNER_ALL) !== OWNER_ALL) await folder.chmod(OWNER_ALL);
    const entries = await unlessGone(readdir(inside, { withFileTypes: true, encoding: "buffer" }));
    for (const entry of entries ?? []) {
      const place = Buffer.concat([Buffer.from(inside), Buffer.from("/"), entry.name]);
      await (entry.isDirectory() ? removeTree(place) : removeFile(place));
    }
  } finally {
    await folder.close();
  }
  await unlessGone(rmdir(path));
}

/** The folder itself, or an error if a link has taken its place. */
async function openFolder(path: Path): Promise<FileHandle> {
  const flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW;
  try {
    return await open(path, flags);
  } catch (error) {
    if (errorCode(error) !== "EACCES") throw error;
    await chmod(path, OWNER_ALL); // Not even its owner may read it.
    return open(path, flags);
  }
}

/** A path that leads into this very folder, even if its name now stands for something else. */
async function wayInto(folder: FileHandle, path: Path): Promise<Path> {
  const { dev, ino } = await folder.stat({ bigint: true });
  const way = process.platform === "darwin" ? `/.vol/${dev}/${ino}` : `/proc/self/fd/${folder.fd}`;
  const found = await stat(way, { bigint: true }).catch(() => null);
  // Not every disk of a Mac and not every container has such a way. There the name has to do.
  return found?.dev === dev && found.ino === ino ? way : path;
}

async function isLink(path: string): Promise<boolean> {
  return (await unlessGone(lstat(path)))?.isSymbolicLink() === true;
}
