/** The variables that an agent gets. */

import type { Targets } from "./targets.ts";

/** What every plugin gets, if it is set. */
const FOR_PLUGINS: readonly string[] = [
  ...["PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TZ"],
  // On Linux they say where the screen and the apps of the user are. Without them a plugin could
  // not open a window or drive a desktop app.
  ...["DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"],
];

export interface VariablesParts {
  readonly targets: Targets;
  /** Those of paihuo itself. */
  readonly environment: Readonly<Record<string, string | undefined>>;
}

/** Our own without the tokens for others: an agent may print them, and then they are in a log. */
export async function agentVariables({ targets, environment }: VariablesParts): Promise<VariablesParts["environment"]> {
  const tokens = await targets.tokenNames();
  return Object.fromEntries(Object.entries(environment).filter(([name]) => !tokens.has(name)));
}

/** Of these only a few, and those that the plugin has `declared`. No setting of paihuo is among them. */
export async function pluginVariables(parts: VariablesParts, declared: readonly string[]): Promise<VariablesParts["environment"]> {
  const all = Object.entries(await agentVariables(parts));
  const wanted = new Set([...FOR_PLUGINS, ...declared]);
  return Object.fromEntries(all.filter(([name]) => (wanted.has(name) || name.startsWith("LC_")) && !name.startsWith("PAIHUO_")));
}
