/**
 * The admin domain's public surface is the page and the assistant model panel
 * (also mounted by the Settings dialog in local mode). The admin dialogs and
 * confirm stay off this barrel, reached through shell/AppDialogs.tsx's dynamic import().
 */
export { default as AdminPage } from "./AdminPage"
export { AgentModelsPanel } from "./AgentModelsPanel"
