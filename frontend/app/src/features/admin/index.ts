/**
 * The admin domain's public surface: the page. The admin dialogs and confirm
 * are only ever reached through the shell's own dynamic import()
 * (AppDialogs.tsx) and stay off this barrel so that lazy chunk keeps splitting.
 */
export { default as AdminPage } from "./AdminPage"
