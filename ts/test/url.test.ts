import assert from "node:assert/strict";
import { test } from "node:test";

import { isHttpUrl, isThisMachine, originOf, partsOf, pathFrom, pathOfFile, queryFields, quote, splitTarget, unquote } from "../src/os/url.ts";
import { a2aVectors } from "./a2a-help.ts";
import { coreVectors } from "./core-help.ts";
import { httpVectors } from "./http-help.ts";

test("the addresses that a config file may have", () => {
  for (const { url, good } of coreVectors.urls) assert.equal(isHttpUrl(url), good, JSON.stringify(url));
});

test("in brackets there has to be an address of version 6", () => {
  // Python 3.9 takes the first four too, and newer ones do not.
  for (const url of ["http://[x]", "http://[1.2.3.4]", "http://x[::1]", "http://[::1]x", "http://[::1]:x"]) {
    assert.equal(isHttpUrl(url), false, url);
  }
  assert.equal(isHttpUrl("https://[fe80::1%25en0]:8977/a"), true); // It cannot be asked, and says so then.
  assert.equal(isHttpUrl("https://[2001:db8::1]:8977?x"), true);
});

test("where a request to an address goes", () => {
  for (const { url, origin } of a2aVectors.places) {
    const { protocol, hostname, port, host } = originOf(url);
    const usual = protocol === "https:" ? 443 : 80;
    assert.deepEqual([protocol.slice(0, -1), hostname.replace(/^\[|\]$/g, ""), Number(port) || usual], origin, url);
    assert.equal(host, port === "" ? hostname : `${hostname}:${port}`);
  }
  // Two that are one have the same words, and nothing of a name is repaired: "127.1" would be this machine then.
  assert.deepEqual(originOf("HTTP://X:0080/a"), originOf("http://x/b"));
  assert.deepEqual(originOf("https://127.1:80"), { protocol: "https:", hostname: "127.1", port: "80", host: "127.1:80" });
  assert.equal(originOf("http://[FE80::1%25En0]").hostname, "[fe80::1%25En0]");
});

test("which addresses are this machine", () => {
  for (const { host, near } of a2aVectors.hosts) assert.equal(isThisMachine(originOf(`http://${host}:80/`)), near, host);
});

test("the parts of an address", () => {
  assert.deepEqual(partsOf("HTTP://X:1/a/../b;c?d?e"), { scheme: "http", place: "X:1", path: "/a/../b;c", query: "d?e" });
  assert.deepEqual(partsOf("a/b:c#d?e"), { scheme: null, place: null, path: "a/b:c", query: null });
  assert.equal(partsOf("//[x"), null);
});

test("where a path in a document leads", () => { // More of them are in a2a-words.test.ts.
  assert.equal(pathFrom("http://x/a/b?c", "d?e#f"), "/a/d?e");
  assert.equal(pathFrom("http://x/a/b?c", " \0 \thttp://y"), "/"); // Newer versions of Python take these away, and older ones do not.
  assert.equal(pathFrom("http://x/a", "mailto:x"), null);
  assert.equal(pathFrom("http://x/a.json", "../b"), "/b"); // There is nothing above the root.
});

test("a name as a part of a path", () => { // More of them are in a2a-server.test.ts.
  assert.equal(quote("cli:a/b c%\u{1f600}~", ":"), "cli:a%2Fb%20c%25%F0%9F%98%80~");
  assert.equal(unquote(quote("cli:a/b c%\u{1f600}~\0")), "cli:a/b c%\u{1f600}~\0");
});

test("what a request asks for", () => {
  for (const { target, path, fields, all_fields } of httpVectors.targets) {
    const found = splitTarget(target);
    assert.equal(found.path, path, target);
    assert.deepEqual([...queryFields(found.query)], fields, target);
    assert.deepEqual([...queryFields(found.query, true)], all_fields, target);
  }
});

test("a host that nobody can read does no harm", () => {
  // Python answers 500 here. No client writes that.
  assert.deepEqual(splitTarget("http://[/health?a=1"), { path: "/health", query: "a=1" });
});

test("what is not ASCII stays as it is", () => {
  assert.equal(unquote("\u6d3e%E6%B4%BB\u00e9%C3"), "\u6d3e\u6d3b\u00e9\ufffd");
});

test("a long query does not take long", () => {
  const began = performance.now();
  for (const query of ["%".repeat(200_000), "&".repeat(200_000), "a=%41&".repeat(30_000), `a=${"+%41".repeat(50_000)}`]) {
    queryFields(query);
    splitTarget(`/${query}${"/;".repeat(50_000)}`);
  }
  assert.ok(performance.now() - began < 5000);
});

test("the path of a file: address, or null if it stands for anything else", () => { // Which files count is in plugins.test.ts.
  const [good, path] = [["file:///a%20b/%E6%B4%BE", " file:/a b/\u6d3e", "File://localhost/a%20b/\t%E6%B4%BE?#"], "/a b/\u6d3e"];
  for (const address of good) assert.equal(pathOfFile(address), path, address);
  // Half a character must not lead to the file that has none of it.
  for (const address of ["file:///%ff.png", "file:///%E6%B4", "file://box/x", "file:///x?y", "file:///x#y", "http:///x", "/x", ""]) {
    assert.equal(pathOfFile(address), null, address);
  }
  assert.equal(pathOfFile("file:x"), "x");
});
