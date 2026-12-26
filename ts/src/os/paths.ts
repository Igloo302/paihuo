/** Paths as people write them into a config file or a task. */

import { lstat, readlink } from "node:fs/promises";
import { homedir, userInfo } from "node:os";
import { dirname, join } from "node:path";

import { stripEnd } from "./text.ts";

/**
 * With the folder of the user in the place of a "~" at the start, as os.path.expanduser() does it.
 * Node cannot look up the folder of somebody else: `~name` stays as it is, unless it is our own.
 */
export function expandUser(path: string, home = homedir()): string {
  if (!path.startsWith("~")) return path;
  const slash = path.indexOf("/");
  const [name, rest] = slash < 0 ? [path.slice(1), ""] : [path.slice(1, slash), path.slice(slash)];
  if (name === "") return stripEnd(home, "/") + rest || "/";
  const own = ownFolder(name);
  return own === null ? path : stripEnd(own, "/") + rest || "/";
}

function ownFolder(name: string): string | null {
  try {
    const me = userInfo();
    return me.username === name ? me.homedir : null;
  } catch {
    return null; // In a container, a user may be a number that the system has no name for.
  }
}

/**
 * The path without links, "." and "..", as os.path.realpath() gives it: what is not there stays as
 * it is written, and so does a link that leads back to itself or that nobody may read.
 */
export async function realPath(path: string): Promise<string> {
  /** The names that are left, the next one last. After a null comes the link that ends there. */
  const rest: (string | null)[] = path.split("/").reverse();
  /** Where each link leads; null as long as that is being found out. */
  const links = new Map<string, string | null>();
  let found = "/";
  while (rest.length > 0) {
    const name = rest.pop() ?? null;
    if (name === null) links.set(rest.pop() ?? "", found);
    else if (name === "..") found = dirname(found);
    else if (name !== "" && name !== ".") {
      const next = join(found, name);
      const known = links.get(next);
      const target = known === undefined ? await linkTarget(next) : null;
      found = known ?? (target?.startsWith("/") ? "/" : target === null ? next : found);
      if (target === null) continue;
      links.set(next, null);
      rest.push(next, null, ...target.split("/").reverse());
    }
  }
  return found;
}

/** Where a link leads, or null if it is none that can be read. */
async function linkTarget(path: string): Promise<string | null> {
  try {
    return (await lstat(path)).isSymbolicLink() ? await readlink(path) : null;
  } catch {
    return null;
  }
}
