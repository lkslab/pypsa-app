/**
 * The admin domain's public surface is the page. The admin dialogs and
 * confirm stay off this barrel, reached only through the shell's own
 * dynamic import() (shell/AppDialogs.tsx), so that lazy chunk keeps splitting.
 */
export { default as AdminPage } from "./AdminPage"
