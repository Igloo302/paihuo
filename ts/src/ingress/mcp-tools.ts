/**
 * The tools of /mcp, as a client gets them: one for each route, with the same name and fields.
 *
 * A model reads the descriptions to know what to do, so each word counts. They are those of
 * paihuo.py, and the vectors in ts/test hold both to the same ones, the numbers of the limits too.
 */

import type { Writable } from "../os/json.ts";

interface Schema {
  readonly type: "object";
  readonly properties: Readonly<Record<string, Writable>>;
  readonly required?: readonly string[];
  readonly additionalProperties: false;
}

export type Tool = {
  readonly name: string;
  readonly description: string;
  readonly annotations: Readonly<Record<string, boolean>>;
  readonly inputSchema: Writable;
};

// A client may let tools that only read run without asking the user. The others end a session or
// let an agent act, and that may be impossible to undo.
const READS = { readOnlyHint: true };
const ACTS = { readOnlyHint: false, destructiveHint: true };

function objectOf(properties: Schema["properties"], required: readonly string[] = []): Writable {
  const needed = required.length > 0 ? { required } : {};
  return { type: "object", properties, ...needed, additionalProperties: false };
}

function tool(
  name: string,
  annotations: Tool["annotations"],
  description: string,
  properties: Schema["properties"] = {},
  required: readonly string[] = [],
): Tool {
  return { name, description, annotations, inputSchema: objectOf(properties, required) };
}

const text = (description: string): Writable => ({ type: "string", description });
const flag = (description: string): Writable => ({ type: "boolean", description });
const whole = (description: string, minimum: number, maximum?: number): Writable => {
  return { type: "integer", description, minimum, maximum };
};

const SID = { sid: text("Session id.") };
const TASK = objectOf(
  {
    id: text("Optional unique branch label (default t1, t2, ...)."),
    target: text("Target name from targets."),
    text: text("Task prompt (overrides top-level text)."),
    folder: text("Optional folder override."),
    model: text("Optional model override."),
    effort: text("Optional reasoning effort override."),
    report: flag("Optional report flag override."),
    timeout: whole("Optional per-task timeout in seconds (1-86400).", 1, 86_400),
  },
  ["target"],
);

export const MCP_TOOLS: readonly Tool[] = [
  tool(
    "targets",
    READS,
    "List available paihuo execution targets grouped by stability tier (each row has tier: 'standard' for Vibe " +
      "Island, ACP, CLI, A2A, and most plugins; 'experimental' for plugins that drive a desktop " +
      "app or web page and may break at any time), with supported models and reasoning efforts. " +
      "The state of each plugin is under 'plugins'.",
  ),
  tool(
    "start",
    ACTS,
    "Start a new agent session on a target with a task prompt, or dispatch a concurrent fan-out batch with tasks " +
      "(mutually exclusive with target). Single mode returns sid at once: call wait, then show. Batch mode enforces " +
      "max_concurrent (default 4, max 16), queues on slot limits (429), isolates branch failures/timeouts, and with " +
      "wait=true waits and returns the converged summary (default timeout 45s). Fields that the target does not use " +
      "are listed in ignored. If it says concurrency limit, too many sessions are open, and finished ones may count " +
      "too: stop those that you started and no longer need.",
    {
      target: text(
        "Target name from targets (e.g. claude, codex, acp:..., cli:..., a2a:..., <plugin>:...). " +
          "<node>/<target> runs on another machine. Mutually exclusive with tasks.",
      ),
      text: text("Task prompt or instruction (in batch mode, used as default text for tasks that omit text)."),
      folder: text(
        "Optional folder to work in, on the machine of the target: an absolute path, or one that begins with ~. " +
          "Without it, ACP and CLI agents work in a folder of paihuo and do not see the project of the user.",
      ),
      model: text("Optional model identifier. A plugin may take something else here, such as the name of a bot."),
      effort: text("Optional reasoning effort level."),
      run: text("Optional run/batch label to group multiple sessions (auto-generated in batch mode if omitted)."),
      report: flag("If true, appends a RESULT: line requirement for show(extract='result')."),
      tasks: {
        type: "array",
        description: "Optional batch of independent tasks to dispatch concurrently (mutually exclusive with target).",
        minItems: 1,
        maxItems: 32,
        items: TASK,
      },
      max_concurrent: whole("Batch mode only: max tasks running at once (1-16, default 4).", 1, 16),
      task_timeout: whole("Batch mode only: default per-task timeout in seconds (1-86400).", 1, 86_400),
      wait: flag("Batch mode only: if true, wait for convergence and return summary."),
      attention: flag("With wait=true: also return when a session has attention during the turn (default false)."),
      timeout: whole("Batch mode with wait=true: max seconds to wait (1-600, default 45).", 1, 600),
    },
  ),
  tool(
    "wait",
    READS,
    "Wait until a session (sid), multiple sessions (sids), or all sessions in a run finish (waiting_for_input, " +
      "done, or failed) or until timeout. With sids, batch runs, or summary=true, isolates branch errors and returns " +
      "counts plus a minimal multi-branch summary with RESULT: conclusions. done only means that the turn is over: a " +
      "CLI target may lack the right to change things, and only its answer says so. If timed_out is true, call wait " +
      "again: the task is still running. Keep timeout below the limit of your client for one tool call. If attention " +
      "is input-required, the agent asks something: read it with show and answer with send. Any other attention " +
      "means that the session waits for the user in Vibe Island: tell the user instead of only waiting again. With " +
      "run or sids, a session with an error could not be asked: if the error stays, tell the user. After node is " +
      "gone it never finishes.",
    {
      sid: text("Session id to wait for (provide sid, sids, or run)."),
      sids: {
        type: "array",
        description: "Multiple session ids to wait for in parallel (provide sid, sids, or run).",
        items: { type: "string" },
        minItems: 1,
        maxItems: 32,
      },
      run: text("Run label to wait for all sessions in that run (provide sid, sids, or run)."),
      summary: flag(
        "Include normalized status, result, counts, and summary text (default true for sids and batch runs, false " +
          "for legacy runs).",
      ),
      timeout: whole("Max seconds to wait (1-600, default 45).", 1, 600),
      attention: flag("Also return when a session has attention and the turn is not over (default false)."),
    },
  ),
  tool(
    "show",
    READS,
    "Read output/transcript of a session, or extract its final RESULT: conclusion line. ACP, CLI, A2A and plugin " +
      "sessions have only their latest turn. At most 6000 characters come at once: if truncated or " +
      "markdown_truncated is true, read what comes before with offset.",
    {
      sid: text("Session id."),
      limit: whole(
        "Optional max number of output items to return (0 returns none). The default is 20, except for Vibe Island " +
          "sessions.",
        0,
      ),
      offset: whole("How many of the newest items to skip (default 0).", 0),
      extract: {
        type: "string",
        enum: ["result"],
        description: "Set to 'result' to extract only the final RESULT: line.",
      },
    },
    ["sid"],
  ),
  tool(
    "send",
    ACTS,
    "Send another message to a session: continue the conversation after its turn, or answer the question of an A2A " +
      "agent. Then call wait again. Read the last answer with show first: the new turn may replace it. An ACP or " +
      "plugin session that has ended is opened again if its agent can do that. That can take 75 seconds; if your " +
      "client gives up earlier, call wait before you send the message again. If it says session expired, start a new " +
      "one. If it says concurrency limit, the conversation stays: send again when another session is done. If it " +
      "says reopen failed, try once more, then tell the user instead of starting a new one. Sessions of some CLI " +
      "targets and of some plugins take no further messages.",
    {
      sid: text("Session id."),
      text: text("The message or the answer."),
      steer: flag("Vibe Island sessions only: passed on to Island as --steer."),
      model: text("Model from this turn on. Only some plugins take it; if the target of another local session does not, 'ignored' says so."),
      effort: text("Thinking level from this turn on, see model."),
    },
    ["sid", "text"],
  ),
  tool(
    "stop",
    ACTS,
    "Stop what a session is doing and end it. A2A sessions cannot be continued afterwards, and ACP, CLI and plugin " +
      "sessions only if note in the result says that the conversation stays. To end one for good, use archive.",
    SID,
    ["sid"],
  ),
  tool(
    "archive",
    ACTS,
    "End a session if it is still running, and hide it from sessions. Its log stays, so show can still read it, " +
      "but send cannot continue it; a Vibe Island session is archived by Vibe Island itself.",
    SID,
    ["sid"],
  ),
  tool(
    "open",
    ACTS,
    "Show the conversation of a finished CLI session in the desktop app of the agent, on the computer that has the " +
      "session. Only when the user asks for it: it should bring the app to the front, and from then on the user goes " +
      "on there and send is refused. exit_code 0 only says that the command worked: ask the user whether the app shows " +
      "the conversation. After the error timeout the app may have it as well: ask the user. With any other exit_code " +
      "it did not open: tell the user the reason in stderr; send works as it did before.",
    SID,
    ["sid"],
  ),
  tool(
    "resume",
    ACTS,
    "Resume a Vibe Island session. Sessions of any other kind are refused: continue them with send, or start a new " +
      "one.",
    SID,
    ["sid"],
  ),
  tool(
    "restart",
    ACTS,
    "Restart a Vibe Island session. Sessions of any other kind are refused: continue them with send, or start a " +
      "new one.",
    SID,
    ["sid"],
  ),
  tool(
    "sessions",
    READS,
    "List all sessions that are not archived, newest first, with activity, attention and result. It has finished " +
      "ones too, until they are archived, so it can be long: if you know the sid, use wait or show. Sessions of " +
      "other machines follow and have node: to start there again, the target is <node>/<target>, because target " +
      "alone means this machine.",
  ),
  tool(
    "pending",
    READS,
    "List only the sessions whose attention is not empty. If it is input-required, read the question with show and " +
      "answer with send; any other attention is for the user in Vibe Island, so tell the user. An agent that only " +
      "ends its answer with a question is not listed: its activity in sessions is waiting_for_input, as after every " +
      "finished turn.",
  ),
  tool(
    "usage",
    READS,
    "Get the usage information of Vibe Island, which has to be installed on the paihuo host. If truncated is true, " +
      "the end is missing.",
  ),
  tool(
    "earlier",
    READS,
    "Get earlier entries from Vibe Island, which has to be installed on the paihuo host. For current sessions use " +
      "sessions. If truncated is true, the end is missing: use a smaller limit.",
    {
      limit: whole("Max number of entries (1-50, default 20).", 1, 50),
    },
  ),
  tool(
    "find",
    READS,
    "Search in Vibe Island, which has to be installed on the paihuo host. It may take as long as timeout: keep " +
      "that below the limit of your client for one tool call. If Vibe Island hangs, it takes 60 seconds or more. If " +
      "truncated is true, the end is missing.",
    {
      q: text("What to search for."),
      timeout: whole("Max seconds to search (1-600, default 30).", 1, 600),
    },
    ["q"],
  ),
  tool(
    "tasks",
    READS,
    "List the tasks of Vibe Island, which has to be installed on the paihuo host. For what you began with start, " +
      "use sessions, wait or show. If truncated is true, the end is missing.",
    {
      pending: flag("If true, only pending tasks."),
    },
  ),
  tool(
    "inbox",
    READS,
    "Read the inbox of Vibe Island, which has to be installed on the paihuo host. For sessions that wait for " +
      "somebody, use pending. If truncated is true, the end is missing: use a smaller limit.",
    {
      limit: whole("Optional max number of entries.", 0),
    },
  ),
  tool(
    "health",
    READS,
    "Check paihuo itself: its version, the number of targets of each kind, and whether Vibe Island is ok, missing " +
      "(not installed), not_running (its app is not open: tell the user to open it) or in error. What it says about " +
      "Vibe Island may be up to a minute old; targets asks Vibe Island at once and gives the names of the targets.",
  ),
];
