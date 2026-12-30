/** Which programs run on this computer. */

import { execFile } from "node:child_process";

const PS = "/bin/ps";
const PS_MS = 2000;
/** Bytes of its answer. A path has some hundred of them at most, and there may be thousands of programs. */
const LIST_MAX = 16_000_000;

/** The paths of all of them, one in each line; "" if nobody knows. That is so on Linux, where ps gives no paths. */
export async function runningPrograms(ps = PS, system: string = process.platform, ms = PS_MS): Promise<string> {
  if (system !== "darwin") return "";
  const options = { timeout: ms, killSignal: "SIGKILL", maxBuffer: LIST_MAX, encoding: "utf8" } as const;
  return new Promise((resolve) => {
    execFile(ps, ["-axo", "comm="], options, (error, stdout) => resolve(error === null ? stdout : ""));
  });
}
