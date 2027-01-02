/** /start must validate before 503 and read core.isPaused immediately before dispatch. */

import assert from "node:assert/strict";
import { test } from "node:test";

import type { Answer, Caller, Core } from "../src/core/core.ts";
import { start } from "../src/ingress/start.ts";
import type { Fields } from "../src/ingress/questions.ts";
import { WrongValue } from "../src/ingress/values.ts";
import { parseJson } from "../src/os/json.ts";
import type { JsonValue } from "../src/os/json.ts";

const caller = { hop: false, may: "all", gone: () => false } as unknown as Caller;

function fields(body: Record<string, JsonValue | undefined>): Fields {
  return (name) => body[name];
}

test("/start re-reads pause after validation for a single task", async () => {
  let paused = true;
  let started = false;
  const core = {
    get isPaused() {
      return paused;
    },
    async nodeRoute() {
      paused = false;
      return false;
    },
    async startFar() {
      return null;
    },
    async start() {
      started = true;
      return { status: 200, body: { sid: "x" } } satisfies Answer;
    },
    async startBatch() {
      throw new Error("unexpected batch");
    },
  } as unknown as Core;

  const answer = await start(core, caller, fields({ target: "cli:echo", text: "ok" }), 60);
  assert.equal(answer.status, 200);
  assert.equal(started, true);
});

test("/start returns 503 when pause flips on during validation", async () => {
  let paused = false;
  let started = false;
  const core = {
    get isPaused() {
      return paused;
    },
    async nodeRoute() {
      paused = true;
      return false;
    },
    async startFar() {
      return null;
    },
    async start() {
      started = true;
      return { status: 200, body: {} } satisfies Answer;
    },
    async startBatch() {
      throw new Error("unexpected batch");
    },
  } as unknown as Core;

  const answer = await start(core, caller, fields({ target: "cli:echo", text: "ok" }), 60);
  assert.equal(answer.status, 503);
  assert.equal((answer.body as { code: string }).code, "dispatch_paused");
  assert.equal(started, false);
});

test("/start node route forwards invalid payloads while unpaused", async () => {
  let startedFar = false;
  const core = {
    get isPaused() {
      return false;
    },
    async nodeRoute() {
      return true;
    },
    async startFar() {
      startedFar = true;
      return { status: 200, body: {} } satisfies Answer;
    },
    async start() {
      throw new Error("unexpected local start");
    },
    async startBatch() {
      throw new Error("unexpected batch");
    },
  } as unknown as Core;

  const answer = await start(core, caller, fields({ target: "node/cli:echo", report: [1] }), 60);
  assert.equal(answer.status, 200);
  assert.equal(startedFar, true);
});

test("/start node route validates invalid payloads while paused", async () => {
  let startedFar = false;
  const core = {
    get isPaused() {
      return true;
    },
    async nodeRoute() {
      return true;
    },
    async startFar() {
      startedFar = true;
      return { status: 200, body: {} } satisfies Answer;
    },
    async start() {
      throw new Error("unexpected local start");
    },
    async startBatch() {
      throw new Error("unexpected batch");
    },
  } as unknown as Core;

  await assert.rejects(
    () => start(core, caller, fields({ target: "node/cli:echo", model: 123, text: "ok" }), 60),
    (error: unknown) => error instanceof WrongValue,
  );
  assert.equal(startedFar, false);
});

test("/start node route returns 400 when pause flips before forward on invalid payload", async () => {
  let pauseReads = 0;
  let startedFar = false;
  const core = {
    get isPaused() {
      pauseReads += 1;
      return pauseReads >= 2;
    },
    async nodeRoute() {
      return true;
    },
    async startFar() {
      startedFar = true;
      return { status: 200, body: {} } satisfies Answer;
    },
    async start() {
      throw new Error("unexpected local start");
    },
    async startBatch() {
      throw new Error("unexpected batch");
    },
  } as unknown as Core;

  await assert.rejects(
    () => start(core, caller, fields({ target: "node/cli:echo", text: "ok", model: 123 }), 60),
    (error: unknown) => error instanceof WrongValue,
  );
  assert.equal(startedFar, false);
});

test("/start node route returns 503 when pause flips after validation", async () => {
  let paused = true;
  let startedFar = false;
  const core = {
    get isPaused() {
      return paused;
    },
    async nodeRoute() {
      return true;
    },
    async startFar() {
      startedFar = true;
      return { status: 200, body: {} } satisfies Answer;
    },
    async start() {
      throw new Error("unexpected local start");
    },
    async startBatch() {
      throw new Error("unexpected batch");
    },
  } as unknown as Core;

  const answer = await start(core, caller, fields({ target: "node/cli:echo", text: "ok" }), 60);
  assert.equal(answer.status, 503);
  assert.equal((answer.body as { code: string }).code, "dispatch_paused");
  assert.equal(startedFar, false);
});

test("/start batch validates invalid payloads before 503", async () => {
  let batched = false;
  const core = {
    get isPaused() {
      return true;
    },
    async nodeRoute() {
      return false;
    },
    async startFar() {
      return null;
    },
    async start() {
      throw new Error("unexpected single");
    },
    async startBatch() {
      batched = true;
      return { status: 200, body: {} } satisfies Answer;
    },
  } as unknown as Core;

  await assert.rejects(
    () => start(core, caller, fields({ tasks: [] }), 60),
    (error: unknown) => error instanceof WrongValue,
  );
  assert.equal(batched, false);

  const batch = { tasks: parseJson('[{"target":"cli:echo","text":"ok"}]') } as Record<string, JsonValue | undefined>;
  const paused = await start(core, caller, fields(batch), 60);
  assert.equal(paused.status, 503);
  assert.equal(batched, false);
});