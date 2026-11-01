/**
 * `NewChatComposer` is not re-exported, its one cross-feature caller
 * lazy-imports it directly for its own code-split chunk, the sanctioned
 * barrel exception. `useFirstChatHandoff` lives under
 * `stores/first-chat-handoff` instead of here for the same reason, so this
 * barrel's static import doesn't drag that chunk into the gate's entry bundle.
 */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { requestNewChat } from "./new-chat"
export { parseSessions, useActiveSessions } from "./sessions"
