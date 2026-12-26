/** Paths as people write them into a config file. */

import { homedir, userInfo } from "node:os";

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
