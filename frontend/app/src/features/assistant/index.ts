/**
 * The assistant domain's public surface is the project workspace's chat panel.
 * `NewChatComposer` itself is not re-exported: its one cross-feature caller
 * (`App.tsx`'s zero-projects landing gate) lazy-imports it directly for its
 * own code-splitting, the sanctioned exception to the barrel rule. The
 * landing gate's handoff store (`useFirstChatHandoff`) lives under
 * `stores/first-chat-handoff` rather than here for the same reason: this
 * barrel's static import of `ProjectAssistantPanel` would otherwise pull that
 * lazily-split panel into the gate's own entry chunk.
 */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { requestNewChat } from "./new-chat"
