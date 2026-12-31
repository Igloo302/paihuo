/** The questions that both versions are asked, as bytes: our own, and all that somebody may get wrong. */

import { httpVectors } from "./http-help.ts";

export interface Question {
  readonly name: string;
  readonly bytes: string;
  /** Afterwards the client closes its half, and waits. */
  readonly half?: boolean;
  /** It may take a second and changes nothing, so others may be asked at the same time. */
  readonly slow?: boolean;
}

const LINE = "HTTP/1.1\r\n";
const UNKNOWN = ["acp-", "acp-abcdef", "cli-none", "box/x", "none-of-ours", "x".repeat(5000)];
const SID = '{"sid": "cli-none"}';
const LISTS = ["/health", "/targets", "/sessions", "/pending"];
/** Also without the key. */
const PATHS = `/usage /tasks /tasks?pending=1 /earlier /earlier?limit=0 /inbox?limit=x /find /find?q=x&timeout=0 /find?q=%20
  /find?q=x /none / /show /show?sid=%20 /show?sid=x&limit=-1 /show?sid=x&offset=x /show?sid=x&extract=all
  /a2a/acp:none/ /.well-known/agent-card.json /mcp /mcp/`.split(/\s+/);
/** For the routes that need a sid, for an unknown one, and for /mcp. */
const BODIES = [
  "", "{", "[]", "5", "null", '"x"', "{}", '{"sid": ""}', '{"sid": 5}', '{"sid": null}', SID, '{"sid": "acp-abcdef"}',
  '{"sid": "none-of-ours"}', '{"sid": "\\ud83d"}', "\ufeff{}", '{"n": NaN}', "[".repeat(100_000),
  `{"n": ${"9".repeat(4001)}}`,
];

/** Messages to /mcp. */
const MESSAGES = [
  '"id": 1, "method": "ping"', '"id": "a", "method": "ping", "params": 5', '"id": 1.0, "method": "ping"', '"id": [1], "method": "ping"',
  '"id": 12345678901234567890, "method": "ping"', '"id": null, "method": "ping"', '"method": "ping"', '"id": 1', '"id": 1, "result": 1',
  '"id": 1, "method": 5', '"id": 1, "method": "none"', '"id": 1, "method": "\\ud83d"', '"id": "\\ud83d", "method": "ping"',
  '"id": 1, "method": "tools/list"', '"id": 1, "method": "tools/list", "params": []', '"id": 1, "method": "initialize"',
  '"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}', '"id": 1, "method": "initialize", "params": 5',
  '"id": 1, "method": "tools/call"', '"id": 1, "method": "tools/call", "params": []', '"id": 1, "method": "tools/call", "params": {"name": ""}',
  '"id": 1, "method": "tools/call", "params": {"name": "none", "arguments": []}', '"id": 1, "method": "tools/call", "params": {"name": "none"}',
  '"id": 1, "method": "tools/call", "params": {"name": "wait", "arguments": 5}', '"id": 1, "id": 2, "method": "ping"',
].map((fields) => `{"jsonrpc": "2.0", ${fields}}`);

/** All of them, in an order that both servers have to keep: some change something. */
export function questions(key: string, sids: readonly string[], runs: readonly string[]): Question[] {
  const auth = `Authorization: Bearer ${key}\r\n`;
  const lists = LISTS.map((path) => get(path, auth));
  const shows = [...sids, ...UNKNOWN].flatMap((sid) => {
    const path = `/show?sid=${encodeURIComponent(sid.toWellFormed())}`;
    const pages = ["", "&limit=2&offset=1", "&limit=0", "&extract=result"].map((more) => get(path + more, auth));
    return [...pages, post("/resume", JSON.stringify({ sid }), auth)];
  });
  const archives = [
    ...sids.map((sid) => post("/archive", JSON.stringify({ sid }), auth)),
    ...sids.slice(0, 5).map((sid) => post("/archive", JSON.stringify({ sid, more: 1 }), auth)),
  ];
  const plain = [...odd(auth), ...a2a(sids, auth), ...heads(auth), ...bodies(auth), ...methods(auth)];
  return [...lists, ...shows, ...plain, ...waits(sids, runs, auth), ...tools(sids, runs, auth), ...archives, ...lists];
}

/** For each session, for many at once, and for each run. A few of them are never over. */
function waits(sids: readonly string[], runs: readonly string[], auth: string): Question[] {
  const asked = [...sids, ...UNKNOWN].filter((sid) => sid.trim() !== "" && !sid.includes(",")).map(encodeURIComponent);
  const some = Array.from({ length: Math.ceil(asked.length / 30) }, (_, n) => asked.slice(30 * n, 30 * n + 30).join(","));
  const queries = [
    ...asked.map((sid) => `sid=${sid}`),
    ...some.flatMap((names) => [`sids=${names}`, `sids=${names}&summary=0`]),
    ...["none", ...runs].flatMap((run) => ["", "&summary=1"].map((more) => `run=${encodeURIComponent(run)}${more}`)),
  ];
  const words = httpVectors.waits.map(({ query }) => get(`/wait?${query}`, auth));
  return [...words, ...queries.map((query) => ({ ...get(`/wait?${query}&timeout=1`, auth), slow: true }))];
}

function tools(sids: readonly string[], runs: readonly string[], auth: string): Question[] {
  const message = (name: string, args: string): string =>
    `{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "${name}", "arguments": ${args}}}`;
  const about = sids.filter((_, n) => n % 4 === 0).map((sid) => JSON.stringify(sid));
  const pages = ['"limit": 2, "offset": 1', '"extract": "result"', '"extract": "all"', '"limit": 1.0', '"offset": "x"'];
  const last = JSON.stringify(sids.at(-1));
  const changing = ["resume", "archive"].flatMap((name) => ["{}", '{"sid": 5}', `{"sid": ${last}}`].map((args) => message(name, args)));
  // Only what is refused: what these do is in side-cli.test.ts.
  const refused = ["{}", '{"sid": 5}', '{"sid": "cli-none"}', '{"target": "cli:none", "text": "x"}', '{"tasks": []}', '{"sid": "x", "text": "\\ud83d"}'];
  const calls = [
    ...["start", "send", "stop"].flatMap((name) => refused.map((args) => message(name, args))),
    ...["targets", "sessions", "pending", "usage", "health"].map((name) => message(name, "{}")),
    ...httpVectors.values.map(({ tool, field, json }) => message(tool, `{"q": "x", "${field}": ${json}}`)),
    ...httpVectors.wait_tools.map(({ json }) => message("wait", json)),
    ...about.flatMap((sid) => pages.map((page) => message("show", `{"sid": ${sid}, ${page}}`))),
    ...about.map((sid) => message("wait", `{"sid": ${sid}, "timeout": 1}`)),
    ...runs.map((run) => message("wait", `{"run": ${JSON.stringify(run)}, "summary": true, "timeout": 1}`)),
  ];
  const lists = [`[${MESSAGES.join(", ")}]`, `[${message("sessions", "{}")}, 5, ${MESSAGES[0]}]`, `[${MESSAGES[6]}]`];
  return [
    ...[...MESSAGES, ...calls].map((body) => ({ ...post("/mcp", body, auth), slow: true })),
    ...[...lists, ...changing].map((body) => post("/mcp", body, auth)),
  ];
}

/** For clients of A2A: the cards, what is there of their tasks, and calls that are none. More of these are in a2a-server.test.ts. */
function a2a(sids: readonly string[], auth: string): Question[] {
  const call = (method: string, params: object): string => JSON.stringify({ jsonrpc: "2.0", id: 1, method, params });
  const targets = ["acp:ok", "acp:echo", "cli:echo", "cli:ours", "cli%3Aours", "a2a:self", "echo:plain", "none"];
  const type = "Content-Type: application/json\r\n";
  return [
    ...targets.flatMap((target) => ["", "/", "/.well-known/agent-card.json", "/.well-known/agent.json", "/x"].map((end) => get(`/a2a/${target}${end}`, "Host: box.example\r\n"))), // Else the port would be in the card.
    get("/a2a/acp:ok/", "Host: box.example\r\nX-Forwarded-Proto: https\r\n"),
    ...targets.map((target) => post(`/a2a/${target}`, call("ListTasks", { includeArtifacts: true }), auth + type)),
    ...sids.map((sid) => post("/a2a/acp:ok/", call("GetTask", { id: sid }), auth)),
    ...BODIES.map((body) => post("/a2a/acp:ok/", body, auth)),
    ...["text/plain", "application/json; charset=x"].map((kind) => post("/a2a/acp:ok/", call("ListTasks", {}), `${auth}Content-Type: ${kind}\r\n`)),
    ...["1.0", "7"].flatMap((version) => [
      post("/a2a/acp:ok/", call("tasks/get", { id: "x" }), `${auth}A2A-Version: ${version}\r\n`),
      post(`/a2a/acp:ok/?A2A-Version=${version}`, call("tasks/get", { id: "x" }), auth),
    ]),
    post("/a2a/acp:ok/", call("ListTasks", {}), ""),
    { name: "a call in chunks", bytes: `POST /a2a/acp:ok ${LINE}${auth}Transfer-Encoding: chunked\r\n\r\n2\r\n[]\r\n0\r\n\r\n` },
  ];
}

function get(target: string, head: string): Question {
  return { name: `GET ${target}`, bytes: `GET ${target} ${LINE}${head}\r\n` };
}

function post(target: string, body: string, head: string): Question {
  const bytes = Buffer.from(body).toString("latin1");
  const all = `POST ${target} ${LINE}${head}Content-Length: ${bytes.length}\r\n\r\n${bytes}`;
  return { name: `POST ${target} ${body.slice(0, 200)}`, bytes: all };
}

function named(cases: Readonly<Record<string, string>>): Question[] {
  return Object.entries(cases).map(([name, bytes]) => ({ name, bytes, half: true }));
}

/** Good HTTP with odd words in it. */
function odd(auth: string): Question[] {
  const keys = httpVectors.keys.map(({ header }) => header).filter((header) => header !== null);
  const pages = httpVectors.pages.map(({ origin, host }) => {
    return get("/mcp", auth + (origin === null ? "" : `Origin: ${origin}\r\n`) + (host === null ? "" : `Host: ${host}\r\n`));
  });
  const posts = ["/start", "/send", "/stop", "/archive", "/open", "/resume", "/restart", "/none", "/mcp"].flatMap((path) => {
    return [...BODIES.map((body) => post(path, body, auth)), post(path, "{}", "")];
  });
  return [
    ...httpVectors.targets.map(({ target }) => get(target, auth)),
    ...keys.map((header) => get("/pending", `Authorization: ${header}\r\n`)),
    ...PATHS.flatMap((path) => [get(path, auth), get(path, "")]),
    ...["/targets", "/sessions", "/show?sid=box/cli-1"].map((path) => get(path, `${auth}X-Paihuo-Hop: 1\r\n`)),
    ...pages,
    ...posts,
  ];
}

/** First lines and headers that no program of today would write. */
function heads(auth: string): Question[] {
  const head = LINE + auth;
  const many = (count: number): string => "A: b\r\n".repeat(count);
  return named({
    "no headers": `GET /health ${LINE}\r\n`,
    "HTTP/1.0": "GET /health HTTP/1.0\r\n\r\n",
    "HTTP/0.9": "GET /health\r\n\r\n",
    "HTTP/1.2": "GET /health HTTP/1.2\r\n\r\n",
    "HTTP/2.0": "GET /health HTTP/2.0\r\n\r\n",
    "HTTP/3.0": "GET /health HTTP/3.0\r\n\r\n",
    "HTTP/x": "GET /health HTTP/x\r\n\r\n",
    "http/1.1": "GET /health http/1.1\r\n\r\n",
    RTSP: `GET /sessions RTSP/1.0\r\n${auth}\r\n`,
    "the start of HTTP/2": "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n",
    "the start of TLS": "\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n",
    nonsense: "nonsense\r\n\r\n",
    "three words, none of them HTTP": "a b c\r\n\r\n",
    "only an end of a line": "\r\n\r\n",
    "an end of a line first": "\r\nGET /health HTTP/1.1\r\n\r\n",
    "line feeds only": "GET /health HTTP/1.1\n\n",
    "more spaces": "GET  /health  HTTP/1.1\r\n\r\n",
    tabs: "GET\t/health\tHTTP/1.1\r\n\r\n",
    "a space in the path": `GET /he alth ${LINE}\r\n`,
    "a path without a slash": `GET health ${head}\r\n`,
    "a path that is a query": `GET ?x ${head}\r\n`,
    "a control character in the path": `GET /he\x01alth ${head}\r\n`,
    "a path that is not ASCII": `GET /\xe6\xb4\xbe ${head}\r\n`,
    "a query that is not ASCII": `GET /show?sid=\xe6\xb4\xbe ${head}\r\n`,
    "a control character in the query": `GET /show?sid=\x7f ${head}\r\n`,
    "another scheme": `GET foo://x/health ${head}\r\n`,
    "another scheme and a semicolon": `GET foo://x/health;y ${head}\r\n`,
    "a scheme without a host": `GET x:/health ${head}\r\n`,
    "a host that nobody can read": `GET http://[/health ${head}\r\n`,
    "a very long path": `GET /${"x".repeat(65_600)} ${head}\r\n`,
    "a long path": `GET /${"x".repeat(65_000)} ${head}\r\n`,
    "the longest header": `GET /pending ${head}A: ${"x".repeat(65_531)}\r\n\r\n`,
    "a header that is one byte too long": `GET /pending ${head}A: ${"x".repeat(65_532)}\r\n\r\n`,
    "a header with a long name and a long value": `GET /pending ${head}${"a".repeat(60_000)}: ${"x".repeat(60_000)}\r\n\r\n`,
    "a header that is far too long": `GET /pending ${head}A: ${"x".repeat(300_000)}\r\n\r\n`,
    "99 headers": `GET /pending ${head}${many(98)}\r\n`,
    "100 headers": `GET /pending ${head}${many(99)}\r\n`,
    "a header without a colon": `GET /pending ${LINE}nonsense\r\n${auth}\r\n`,
    "a header without a name": `GET /pending ${LINE}: x\r\n${auth}\r\n`,
    "a space before the colon": `GET /pending ${LINE}${auth.replace(":", " :")}\r\n`,
    "a header on two lines": `GET /pending ${LINE}${auth.replace("Bearer ", "Bearer\r\n ")}\r\n`,
    "a zero byte in a header": `GET /pending ${head}A: \0\r\n\r\n`,
    "a header that is not ASCII": `GET /pending ${head}A: \xe6\r\n\r\n`,
    "a header in capitals": `GET /pending ${LINE}${auth.replace("Authorization", "AUTHORIZATION")}\r\n`,
    "two keys, the first one right": `GET /pending ${head}Authorization: Bearer x\r\n\r\n`,
    "two keys, the first one wrong": `GET /pending ${LINE}Authorization: Bearer x\r\n${auth}\r\n`,
    "a space after an origin": `GET /mcp ${head}Origin: http://localhost \r\n\r\n`,
    "two origins": `GET /mcp ${head}Origin: http://localhost\r\nOrigin: http://evil.example\r\n\r\n`,
    "keep-alive": `GET /health ${LINE}Connection: keep-alive\r\n\r\nGET /health ${LINE}\r\n`,
    "an upgrade": `GET /health ${LINE}Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n`,
    "a request that is cut off in its first line": "GET /health HT",
    "one that is cut off after it": `GET /health ${LINE}`,
    "one that is cut off in its headers": `GET /health ${LINE}Host: x\r\n`,
  });
}

/** Lengths and chunks that are not right, and sizes at the limit. */
function bodies(auth: string): Question[] {
  const [head, bare] = [`POST /archive ${LINE}${auth}`, `POST /archive ${LINE}`];
  const chunked = `${head}Transfer-Encoding: chunked\r\n`;
  const size = SID.length.toString(16);
  const good = `${size}\r\n${SID}\r\n0\r\n\r\n`;
  const [large, larger] = [1_000_000, 1_000_001];
  const tooLarge = `Content-Length: ${larger}\r\n\r\n${SID.padEnd(larger)}`;
  const twoChunks = `0a;x=y\r\n${SID.slice(0, 10)}\r\n${(SID.length - 10).toString(16).toUpperCase()}\r\n${SID.slice(10)}\r\n`;
  return named({
    "a body for GET": `GET /health ${LINE}Content-Length: 5\r\n\r\nhello`,
    "a body that nobody has announced": `${head}\r\n${SID}`,
    "a length of 0": `${head}Content-Length: 0\r\n\r\n${SID}`,
    "a space after a length": `${head}Content-Length: ${SID.length} \r\n\r\n${SID}`,
    "a length that is no number": `${head}Content-Length: x\r\n\r\n`,
    "a length below 0": `${head}Content-Length: -1\r\n\r\n`,
    "a length with a sign": `${head}Content-Length: +${SID.length}\r\n\r\n${SID}`,
    "two lengths": `${head}Content-Length: ${SID.length}\r\nContent-Length: ${SID.length}\r\n\r\n${SID}`,
    "a length that is too short": `${head}Content-Length: 5\r\n\r\n${SID}`,
    "a length that is too long": `${head}Content-Length: 50\r\n\r\n${SID}`,
    "a length that is too long for a wrong key": `${bare}Content-Length: 50\r\n\r\n${SID}`,
    "the largest body": `${head}Content-Length: ${large}\r\n\r\n${SID.padEnd(large)}`,
    "a body that is too large": `${head}${tooLarge}`,
    "one that is cut off": `${head}Content-Length: 2000000\r\n\r\n${SID}`,
    "one for /mcp that is cut off": `POST /mcp ${LINE}${auth}Content-Length: 2000000\r\n\r\n${SID}`,
    "one for /mcp": `POST /mcp ${LINE}${auth}${tooLarge}`,
    "a call to /a2a with a length that is too long": `POST /a2a/acp:ok/ ${LINE}${auth}Content-Length: 500\r\n\r\n{"jsonrpc": "2.0", "id": 1, "method": "ListTasks"}`,
    "one for /a2a": `POST /a2a/acp:ok/ ${LINE}${auth}${tooLarge}`,
    "one for a target that is not there": `POST /a2a/acp:none/ ${LINE}${auth}${tooLarge}`,
    "one with a wrong key": `${bare}${tooLarge}`,
    chunks: `${chunked}\r\n${good}`,
    "chunks with more in them": `${chunked}\r\n${twoChunks}0;z\r\nA: b\r\n\r\n`,
    "chunks in capitals, after gzip": `${chunked.replace("chunked", "gzip, CHUNKED")}\r\n${good}`,
    "chunks over HTTP/1.0": `${chunked.replace("HTTP/1.1", "HTTP/1.0")}\r\n${good}`,
    "chunks and a length": `${chunked}Content-Length: 5\r\n\r\n${good}`,
    "chunks, said twice": `${chunked}Transfer-Encoding: chunked\r\n\r\n${good}`,
    "chunks after identity": `${head}Transfer-Encoding: identity\r\nTransfer-Encoding: chunked\r\n\r\n${good}`,
    "chunks before gzip": `${chunked.replace("chunked", "chunked, gzip")}\r\n${good}`,
    "a coding that ends like chunks": `${chunked.replace("chunked", "xchunked")}\r\n${good}`,
    "identity and a length": `${head}Transfer-Encoding: identity\r\nContent-Length: ${SID.length}\r\n\r\n${SID}`,
    "chunks without the last empty line": `${chunked}\r\n${good.slice(0, -2)}`,
    "a chunk with a text in quotes": `${chunked}\r\n${size};a="q"\r\n${SID}\r\n0\r\n\r\n`,
    "a chunk with quotes alone": `${chunked}\r\n${size};"q"\r\n${SID}\r\n0\r\n\r\n`,
    "a chunk with a very long extension": `${chunked}\r\n${size};a=${"x".repeat(5000)}\r\n${SID}\r\n0\r\n\r\n`,
    "a chunk with a bad size": `${chunked}\r\nxx\r\n${SID}\r\n0\r\n\r\n`,
    "a chunk that is longer than it says": `${chunked}\r\n5\r\n${SID}\r\n0\r\n\r\n`,
    "a chunk with a space after its size": `${chunked}\r\n${size} \r\n${SID}\r\n0\r\n\r\n`,
    "chunks with line feeds only": `${chunked}\r\n${size}\n${SID}\n0\n\n`,
    "chunks without an end": `${chunked}\r\n${size}\r\n${SID}\r\n`,
    "too large in chunks": `${chunked}\r\n${larger.toString(16)}\r\n${SID.padEnd(larger)}\r\n0\r\n\r\n`,
    "another coding": `${head}Transfer-Encoding: gzip\r\n\r\n${SID}`,
    "a zero byte in a sid": `${head}Content-Length: 19\r\n\r\n{"sid": "x\\u0000y"}`,
    "something to expect": `${head}Expect: tea\r\nContent-Length: ${SID.length}\r\n\r\n${SID}`,
  });
}

function methods(auth: string): Question[] {
  const odd = ["HEAD", "OPTIONS", "TRACE", "CONNECT", "TEA", "get", "PROPFIND"];
  const known = ["PUT", "PATCH", "DELETE"].flatMap((method) =>
    ["/health", "/mcp", "/mcp/", "/start", "/none"].flatMap((path) => [
      { name: `${method} ${path}`, bytes: `${method} ${path} ${LINE}${auth}\r\n` },
      { name: `${method} ${path} without a key`, bytes: `${method} ${path} ${LINE}\r\n` },
    ]),
  );
  return [...odd.map((method) => ({ name: method, bytes: `${method} /health ${LINE}\r\n` })), ...known];
}
