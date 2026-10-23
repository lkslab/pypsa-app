/**
 * The assistant domain's public surface is the project workspace's chat panel,
 * plus the naming of the knowledge documents its Context tab opens as tabs.
 *
 * `NewChatComposer` is not re-exported, its one cross-feature caller
 * lazy-imports it directly for its own code-split chunk, the sanctioned
 * barrel exception. `useFirstChatHandoff` lives under
 * `stores/first-chat-handoff` instead of here for the same reason, so this
 * barrel's static import doesn't drag that chunk into the gate's entry bundle.
 */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { knowledgeTitle, INSTRUCTIONS_PATH } from "./context"
export { requestNewChat } from "./new-chat"
export { requestChatMessage } from "./chat-intents"
