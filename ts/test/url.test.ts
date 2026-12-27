import assert from "node:assert/strict";
import { test } from "node:test";

import { isHttpUrl, pathOfFile, queryFields, splitTarget, unquote } from "../src/os/url.ts";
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
