/**
 * The assistant domain's public surface is the project workspace's chat panel.
 * `NewChatComposer` itself is not re-exported: its one cross-feature caller
 * (`App.tsx`'s zero-projects landing gate) lazy-imports it directly for its
 * own code-splitting, the sanctioned exception to the barrel rule.
 */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { requestNewChat, useFirstChatHandoff } from "./new-chat"
