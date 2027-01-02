import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

const SRC = join(import.meta.dirname, "../src");
/** What reaches other machines, or a module of Node, without an import. */
const BY_ITSELF = /\b(?:fetch|WebSocket|EventSource|getBuiltinModule)\b/;

function modules(folder: string): { readonly name: string; readonly text: string }[] {
  const names = readdirSync(join(SRC, folder), { recursive: true, encoding: "utf8" }).filter((name) => name.endsWith(".ts"));
  return names.map((name) => ({ name: `${folder}/${name}`, text: readFileSync(join(SRC, folder, name), "utf8") }));
}

/** Everything that a module takes from elsewhere. */
function imported(text: string): string[] {
  const names = text.matchAll(/(?:\bfrom\s+|\bimport\s+|\b(?:import|require)\s*\(\s*)["'`]([^"'`]+)["'`]/g);
  return [...names].map(([, name = ""]) => name);
}

test("core/ knows nothing of HTTP, of a key or of a socket", () => {
  const found = modules("core");
  assert.ok(found.length >= 8);
  for (const { name, text } of found) {
    for (const from of imported(text)) {
      const isAllowed = /^\.\/[a-z0-9-]+\.ts$|^\.\.\/(os\/[a-z-]+|version)\.ts$|^node:(fs|fs\/promises|os|path)$/.test(from);
      assert.ok(isAllowed, `${name} imports ${from}`);
    }
    // The environment belongs to who starts the server, and so does the end of the process.
    assert.doesNotMatch(text, /api[-_ ]?key|authorization|bearer|\bheaders?\b|process\.(env|exit)|\beval\b/i, name);
  }
});

test("whoever asks another machine does it with os/http-client.ts, which has the limits", () => {
  for (const slip of ['fetch("http://x")', 'new WebSocket("ws://x")', 'process.getBuiltinModule("node:http")']) {
    assert.match(slip, BY_ITSELF);
  }
  for (const { name, text } of modules(".")) assert.doesNotMatch(text, BY_ITSELF, name);
});

test("os/ knows nothing of what is above it", () => {
  for (const { name, text } of modules("os")) {
    for (const from of imported(text)) assert.match(from, /^\.\/[a-z-]+\.ts$|^node:/, `${name} imports ${from}`);
  }
});

test("ingress/ knows of core/ only what core.ts has for it", () => {
  const found = modules("ingress");
  assert.ok(found.length >= 6);
  for (const { name, text } of found) {
    for (const from of imported(text)) {
      const isAllowed = /^\.\/[a-z0-9-]+\.ts$|^\.\.\/(os\/[a-z-]+|core\/core|version)\.ts$|^node:/.test(from);
      assert.ok(isAllowed, `${name} imports ${from}`);
    }
    assert.doesNotMatch(text, /process\.(env|exit|stderr|stdout)|\bconsole\b|\beval\b/, name);
  }
});

test("only listen.ts and exchange.ts touch node:http or socket modules in ingress/", () => {
  for (const { name, text } of modules("ingress")) {
    if (name === "ingress/listen.ts" || name === "ingress/exchange.ts") continue;
    for (const from of imported(text)) {
      assert.doesNotMatch(from, /^node:(?:http|https|http2|net|tls|dgram)$/, `${name} imports ${from}`);
    }
  }
});

test("there is no package that somebody has to install", () => {
  for (const { name, text } of modules(".")) {
    for (const from of imported(text)) assert.match(from, /^\.{1,2}\/[a-z0-9/-]+\.ts$|^node:/, `${name} imports ${from}`);
  }
});

test("no module is too long", () => {
  for (const { name, text } of modules(".")) {
    const lines = text.split("\n");
    assert.ok(lines.length <= 301, `${name} has ${lines.length - 1} lines`);
  }
});
