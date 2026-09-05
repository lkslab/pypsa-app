/**
 * The networks domain's public surface is the two routed pages and the lens
 * embedded in the workspace. The networks dialogs and confirms stay off this
 * barrel, reached only through the shell's own dynamic import()
 * (AppDialogs.tsx), so that lazy chunk keeps splitting.
 */
export { default as NetworksListPage } from "./NetworksListPage"
export { default as NetworkPage } from "./NetworkPage"
export { NetworkLensBody, NetworkLensToggle } from "./NetworkLens"
