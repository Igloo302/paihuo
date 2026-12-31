/**
 * For `node --import`, before paihuo: it gets the program in TEST_PS in the place of /bin/ps. So no test
 * depends on what runs on this computer, or looks for the Vibe Island of its user.
 */

import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";

const { execFile } = childProcess;
const standIn = process.env["TEST_PS"] ?? "/nonexistent/ps";

function withStandIn(file: string, ...others: unknown[]): unknown {
  return Reflect.apply(execFile, childProcess, [file === "/bin/ps" ? standIn : file, ...others]);
}

childProcess.execFile = withStandIn as typeof execFile;
syncBuiltinESMExports();
