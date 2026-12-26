/** What the Core is made of, for whoever starts paihuo. */

import type { Programs } from "./conversations.ts";
import type { StoreParts } from "./store.ts";

export interface CoreParts extends StoreParts {
  /** With registry.json, logs/ and the config files. Its lock has to be ours already. */
  readonly folder: string;
  /** Of the user; by default as the system says. */
  readonly home?: string;
  /** Sessions without activity for so many days are removed; 0 keeps all of them. */
  readonly keepDays: number;
  /** Where agents keep their conversations; by default in the folder of the user. */
  readonly programs?: Programs;
  /** The only folders in which tasks may run; without them, that of the user but for its private parts. */
  readonly folders?: readonly string[] | null;
  /** The variables of paihuo, which the agents get too; by default none. */
  readonly environment?: Readonly<Record<string, string | undefined>>;
}
