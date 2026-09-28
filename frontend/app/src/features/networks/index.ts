/**
 * The networks domain's public surface is the tab-kind descriptor `TabPage`
 * renders the network tab through. The networks dialogs and confirms stay off
 * this barrel, reached only through the shell's own dynamic import()
 * (AppDialogs.tsx), so that lazy chunk keeps splitting.
 */
export { NETWORK_KIND } from "./sections"
