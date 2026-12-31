/** The addresses of a name. The system looks it up in a thread that nobody can end, and that takes long if its machine is off. */

import { lookup as lookupName } from "node:dns/promises";

/**
 * What has to be in the environment when Node is started for paihuo.
 *
 * Node looks up only two names at a time, unless it has more threads. One whose machine is off
 * keeps its thread for many seconds, also after we have given up. With two of them no other node
 * could be reached by its name. main.ts sets it itself. That is early enough for Node 24 to 26, but
 * no promise: loading a program may need the threads already.
 */
export const NODE_NEEDS = { UV_THREADPOOL_SIZE: "32" } as const;

export type Lookup = (host: string) => Promise<readonly { readonly address: string }[]>;

/** Looks up a name only once at a time, or a node that is off would keep more and more threads. */
export function oncePerName(lookup: Lookup): Lookup {
  const running = new Map<string, ReturnType<Lookup>>();
  return (host) => {
    const found = running.get(host) ?? lookup(host).finally(() => running.delete(host));
    running.set(host, found);
    return found;
  };
}

let lookups = 0;
export const allAddresses = oncePerName((host) => {
  lookups += 1;
  return lookupName(host, { all: true, order: "verbatim" }).finally(() => (lookups -= 1));
});

/** Whether somebody still looks up a name. Nobody can end that, and Node does not exit before it is over. */
export function isLookingUp(): boolean {
  return lookups > 0;
}
