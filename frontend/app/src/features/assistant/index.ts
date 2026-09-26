/** The assistant domain's public surface is the project workspace's chat panel. */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { requestNewChat } from "./new-chat"
// The turn stream hook (lib/api/agent-stream.ts) applies this table to every
// tool-result event, so it reaches back in through the barrel like any other
// cross-feature caller.
export { toolEffectKeys, type ToolEffectContext } from "./tool-effects"
