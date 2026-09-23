/**
 * The assistant domain's public surface is the project workspace's chat panel,
 * plus the settled-monitor chip the runs domain reuses for RunChip so the two
 * chip families share one look.
 */
export { default as ProjectAssistantPanel } from "./ProjectAssistantPanel"
export { requestNewChat } from "./new-chat"
export { RenameInput } from "./RenameInput"
export { MonitorChip } from "./MonitorChip"
