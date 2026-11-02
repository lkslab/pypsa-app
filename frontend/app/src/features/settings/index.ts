/**
 * The settings domain's public surface is the assistant model panel, shown in
 * the Settings dialog in local mode and mounted directly by Admin's Models
 * tab. The Settings dialog stays off this barrel, reached only through
 * shell/AppDialogs.tsx's own dynamic import(), so that lazy chunk keeps splitting.
 */
export { AgentModelsPanel } from "./AgentModelsPanel"
