/**
 * The settings domain's public surface is its section registry. The dialog
 * stays off this barrel, reached through shell/AppDialogs.tsx's dynamic import().
 */
export { resolveSection, SETTINGS_SECTIONS, useLastSettingsSection } from "./sections"
