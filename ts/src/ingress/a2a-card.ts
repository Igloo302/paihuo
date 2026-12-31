/** The Agent Card of a target. Anyone may read it, so it says nothing about the config. */

import { createHash } from "node:crypto";

import { writeJson } from "../os/json.ts";
import type { Writable } from "../os/json.ts";
import { quote } from "../os/url.ts";
import { VERSION } from "../version.ts";
import type { Reply, Request } from "./reply.ts";

/** A name or an address, maybe with a port. Anything else is not repeated. */
const HOST = /^(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::[0-9]{1,5})?$/;
const TEXT = ["text/plain"];
const REMEMBERS = "Use the same contextId to continue the conversation.";
const FORGETS = "Every message starts a new run without memory of earlier ones.";

export function cardReply(target: string, remembers: boolean, request: Request): Reply {
  const text = writeJson(cardOf(target, remembers, `${originOf(request)}/a2a/${quote(target, ":")}/`));
  const etag = createHash("sha256").update(text).digest("hex").slice(0, 32);
  return { status: 200, headers: { "Cache-Control": "private, max-age=60", ETag: `"${etag}"` }, text };
}

/** The address that the client has used, so that the card works through a proxy too. */
function originOf(request: Request): string {
  const host = request.header("Host") ?? "";
  // Tailscale Serve sets this header, and passes on the Host of the client.
  const scheme = request.header("X-Forwarded-Proto") === "https" ? "https" : "http";
  return `${scheme}://${HOST.test(host) ? host : `127.0.0.1:${request.port}`}`;
}

/** It has the fields of 1.0 and of 0.3; their names do not get in each other's way. */
function cardOf(target: string, remembers: boolean, url: string): Writable {
  return {
    name: `paihuo ${target}`,
    description: `Runs a task with the local agent ${target} through paihuo. Text in, text out. A task can take several minutes.`,
    version: VERSION,
    supportedInterfaces: ["1.0", "0.3"].map((protocolVersion) => ({ url, protocolBinding: "JSONRPC", protocolVersion })),
    capabilities: { streaming: false, pushNotifications: false, extendedAgentCard: false },
    defaultInputModes: TEXT,
    defaultOutputModes: TEXT,
    skills: [{ id: "run-task", name: "Run a task", description: `Send the task as text. ${remembers ? REMEMBERS : FORGETS}`, tags: ["agent", "task"] }],
    securitySchemes: { bearer: { httpAuthSecurityScheme: { scheme: "Bearer" }, type: "http", scheme: "bearer" } },
    securityRequirements: [{ schemes: { bearer: { list: [] } } }],
    url,
    preferredTransport: "JSONRPC",
    protocolVersion: "0.3.0",
    security: [{ bearer: [] }],
  };
}
