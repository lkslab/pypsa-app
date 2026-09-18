/**
 * The assistant domain's public surface is the project workspace's chat panel,
 * plus the naming of the knowledge documents its Context tab opens as tabs.
 */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { knowledgeTitle, INSTRUCTIONS_PATH } from "./context"
export { requestNewChat } from "./new-chat"
export { RenameInput } from "./RenameInput"
