/** The kinds of lines, items, events and files that Codex has. What is not in here may be missed. */

import type { JsonObject } from "../os/json.ts";

export const LINES: readonly string[] = `dynamic_tools_updated inter_agent_communication
  inter_agent_communication_metadata retained_context security_risk_score session_meta token_usage_record turn_context
  world_state`.split(/\s+/);
/** Next to messages, thoughts, calls and their results. Another agent speaks in an `agent_message`. */
export const ITEMS: readonly string[] = `additional_tools agent_message compaction compaction_summary compaction_trigger
  configuration_update context_compaction ghost_snapshot other`.split(/\s+/);
/** Of the screen, and for programs that show a thread. The words in them are elsewhere, too. */
export const EVENTS: readonly string[] = `agent_reasoning agent_reasoning_raw_content agent_reasoning_section_break
  background_event collab_agent_interaction_end collab_agent_spawn_end collab_close_end collab_resume_end
  collab_waiting_end context_compacted dynamic_tool_call_request dynamic_tool_call_response entered_review_mode
  exec_command_begin exec_command_end exited_review_mode guardian_assessment image_generation_end mcp_tool_call_begin
  mcp_tool_call_end patch_apply_begin patch_apply_end raw_response_completed stream_error sub_agent_activity
  thread_goal_updated thread_name_updated thread_settings_applied token_count turn_diff view_image_tool_call warning
  web_search_begin web_search_end`.split(/\s+/);
/** The same, as they are kept today. */
export const COMPLETED: readonly string[] = `CollabAgentToolCall CommandExecution ContextCompaction DynamicToolCall
  EnteredReviewMode ExitedReviewMode Extension FileChange FunctionCallOutput HookPrompt ImageGeneration ImageView
  McpToolCall Plan Reasoning SubAgentActivity WebSearch`.split(/\s+/);
/** Where a call may have what the tool has to do. */
export const INPUTS: readonly string[] = ["arguments", "input", "action", "revised_prompt"];
/** Files that a tool has given back, and as what they are named here. */
export const GIVEN: ReadonlyMap<string, string> = new Map([["input_audio", "audio"], ["input_image", "image"]]);
/** What the user has sent next to his words, and as what it is named here. */
export const SENT: ReadonlyMap<string, string> = new Map([
  ["image", "image"], ["local_image", "image"], ["audio", "audio"], ["local_audio", "audio"],
]);
const SENT_LISTS: ReadonlyMap<string, string> = new Map([
  ["images", "image"], ["local_images", "image"], ["file_ids", "image"], ["audio", "audio"], ["local_audio", "audio"],
]);
/** Once, his settings came as messages of the user, too. */
export const SETTINGS: readonly string[] = ["environment_context", "user_instructions"];

/** What a user has sent next to his words, in the old form: a list for each kind. */
export function sentIn(payload: JsonObject): string[] {
  return [...SENT_LISTS].flatMap(([name, type]) => {
    const list = payload.get(name) ?? [];
    return Array.isArray(list) ? list.map(() => type) : [type];
  });
}
