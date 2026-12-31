/** A task as its client gets it, in the form of A2A 1.0 or of 0.3. */

import { textParts } from "../core/core.ts";
import type { ClientTask } from "../core/core.ts";
import type { Writable } from "../os/json.ts";
import { countCharacters, lastCharacters } from "../os/text.ts";

const TEXT_MAX = 100_000;
const NO_TEXT = "The agent finished without any text.";
const CANCELED = "The task was canceled.";

/**
 * A task that has failed has no artifact: a client shows the first text that it finds, and half an
 * answer would hide the reason.
 */
export function taskIn(isOld: boolean, task: ClientTask): Writable {
  const { id, sid, context, state, changed, result, said, note } = task;
  const text = said === null ? "" : ended(said);
  const isSilent = state === "completed" && said !== null && text === "";
  const words = state === "failed" || state === "canceled" ? reasonOf(task, text) : isSilent ? NO_TEXT : "";
  const about = { messageId: `${id}-status`, taskId: id, contextId: context, role: isOld ? "agent" : "ROLE_AGENT", parts: textParts(words, isOld) };
  const message = words === "" ? {} : { message: { ...about, ...(isOld ? { kind: "message" } : {}) } };
  const output = { artifactId: "output", name: "output", parts: textParts(text, isOld) };
  return {
    id,
    contextId: context,
    status: { state: isOld ? state : `TASK_STATE_${state.toUpperCase()}`, timestamp: changed, ...message },
    ...(state === "completed" && text !== "" ? { artifacts: [output] } : {}),
    metadata: { paihuo: { sid, result, ...(note === null ? {} : { note }) } },
    ...(isOld ? { kind: "task" } : {}),
  };
}

function reasonOf({ state, result }: ClientTask, text: string): string {
  const reason = state === "canceled" ? CANCELED : result;
  return text === "" ? reason : `${reason}\n\n${text}`;
}

/** Of a long text the end counts: there is the conclusion. */
function ended({ text, cut }: NonNullable<ClientTask["said"]>): string {
  const more = text.length > TEXT_MAX ? countCharacters(text) - TEXT_MAX : 0;
  if (more <= 0) return text;
  return `[paihuo: ${cut ? "more than " : ""}the first ${more} characters were cut]\n${lastCharacters(text, TEXT_MAX)}`;
}
