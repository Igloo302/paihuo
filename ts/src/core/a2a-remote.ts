/** What the entry of a session keeps of its conversation with an A2A agent, for the next turn. */

import { isJsonObject, isTruthy } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { isHttpUrl, isPath } from "../os/url.ts";
import { isA2aVersion } from "./a2a-protocol.ts";
import type { Interface } from "./a2a-words.ts";
import { withFields } from "./frozen.ts";
import type { Entry } from "./frozen.ts";

export interface Remote extends Interface {
  /** That of the target when the conversation began. */
  readonly url: string;
  /** Under which the agent knows the conversation; "" if it has not said. */
  readonly context: string;
  /** The last task, or "" if there is none or it takes no message any more. */
  readonly task: string;
  /** Whether that task waits for an answer. */
  readonly open: boolean;
}

/** Null if something of it is missing or wrong. Then nobody can go on with the conversation. */
export function remoteIn(entry: Entry | undefined): Remote | null {
  const all = entry?.get("remote");
  if (!isJsonObject(all)) return null;
  const [path, version, tenant, url, context, task] = ["path", "version", "tenant", "url", "context", "task"].map((name) => {
    const value = all.get(name);
    return typeof value === "string" ? value : null;
  });
  if (path == null || version == null || tenant == null || url == null || context == null || task == null) return null;
  if (!isPath(path) || !isA2aVersion(version) || !isHttpUrl(url)) return null;
  return { path, version, tenant, url, context, task, open: isTruthy(all.get("open")) };
}

/** The field for the entry. What another version has put there stays. */
export function remoteField(remote: Remote, entry?: Entry): JsonObject {
  const before = entry?.get("remote");
  return withFields(isJsonObject(before) ? before : undefined, { ...remote });
}
