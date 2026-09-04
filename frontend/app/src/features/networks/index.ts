/**
 * The networks domain's public surface: the two routed pages and the lens
 * embedded in the workspace. The networks dialogs and confirms are only ever
 * reached through the shell's own dynamic import() (AppDialogs.tsx) and stay
 * off this barrel so that lazy chunk keeps splitting.
 */
export { default as NetworksListPage } from "./NetworksListPage"
export { default as NetworkPage } from "./NetworkPage"
export { NetworkLensBody, NetworkLensToggle } from "./NetworkLens"
