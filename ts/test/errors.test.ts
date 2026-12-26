import assert from "node:assert/strict";
import { mkdirSync, openSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { getSystemErrorName } from "node:util";

import { UnsupportedSystemError, describeError, errorCode, refuseWindows, systemWords } from "../src/os/errors.ts";
import { folder, python } from "./help.ts";

function systemError(code: string, errno: number): Error {
  return Object.assign(new Error(`${code}: in the words of node`), { code, errno: -errno });
}

test("the words of the system are those of Python here", () => {
  const codes =
    "E2BIG EACCES EADDRINUSE EADDRNOTAVAIL EAGAIN EBADF EBUSY EDQUOT ECONNABORTED ECONNREFUSED ECONNRESET EEXIST EFBIG " +
    "EHOSTUNREACH EINVAL EIO EISDIR ELOOP EMFILE ENAMETOOLONG ENETDOWN ENETUNREACH ENFILE ENOENT ENOEXEC ENOMEM " +
    "ENOSPC ENOTCONN ENOTDIR ENOTEMPTY ENOTSUP ENXIO EPERM EPIPE EROFS ESRCH ETIMEDOUT ETXTBSY EXDEV";
  const script = `
import errno, json, os, sys
print(json.dumps({c: [getattr(errno, c), os.strerror(getattr(errno, c))] for c in sys.argv[1].split()}))`;
  const known = JSON.parse(python(script, codes)) as Record<string, [number, string]>;
  assert.equal(Object.keys(known).length, codes.split(" ").length);
  for (const [code, [errno, words]] of Object.entries(known)) {
    assert.equal(systemWords(systemError(code, errno)), words, code);
    assert.equal(systemWords(systemError(getSystemErrorName(-errno), errno)), words, code);
    assert.equal(describeError(systemError(code, errno), "a'b"), `[Errno ${errno}] ${words}: "a'b"`);
  }
});

test("a name that nobody knows", () => {
  const script = `
import ctypes, json, socket
say = ctypes.CDLL(None).gai_strerror
say.restype = ctypes.c_char_p
print(json.dumps([say(code).decode() for code in (socket.EAI_NONAME, socket.EAI_AGAIN)]))`;
  const words = JSON.parse(python(script)) as string[];
  assert.deepEqual([systemWords(systemError("ENOTFOUND", 3008)), systemWords(systemError("EAI_AGAIN", 3001))], words);
});

test("an error of a real file reads like that of Python", (t) => {
  const path = folder(t);
  mkdirSync(join(path, "d"));
  writeFileSync(join(path, "f"), "");
  const script = `
import sys
try: open(sys.argv[1], sys.argv[2])
except OSError as exc: print(exc, exc.strerror, sep="|")`;
  for (const [name, mode] of [["missing", "r"], ["d", "w"], ["f/x", "r"], ["n".repeat(300), "r"]] as const) {
    const file = join(path, name);
    assert.throws(
      () => openSync(file, mode),
      (error) => python(script, file, mode) === `${describeError(error)}|${systemWords(error)}\n`,
    );
  }
  assert.throws(
    () => readFileSync(openSync(join(path, "d"), "r")), // An error without a path.
    (error) => describeError(error) === "[Errno 21] Is a directory",
  );
});

test("errors that are not of the system keep their words", () => {
  assert.equal(systemWords(new TypeError("odd")), "odd");
  assert.equal(describeError(new TypeError("odd"), "x"), "odd");
  assert.equal(systemWords("just a text"), "just a text");
  const unknown = "Unknown system error -999";
  assert.equal(describeError(Object.assign(new Error(unknown), { errno: -999, code: unknown })), `[Errno 999] ${unknown}`);
  assert.equal(errorCode(systemError("ENOENT", 2)), "ENOENT");
  for (const other of [new Error("x"), "x", null, undefined, { code: 5 }]) assert.equal(errorCode(other), "");
});

test("Windows is refused in one clear sentence", (t) => {
  assert.doesNotThrow(() => refuseWindows());
  const real = process.platform;
  t.after(() => Object.defineProperty(process, "platform", { value: real }));
  Object.defineProperty(process, "platform", { value: "win32" });
  assert.throws(() => refuseWindows(), UnsupportedSystemError);
  assert.throws(() => refuseWindows(), { message: "paihuo does not run on Windows yet" });
});
