/**
 * The networks domain's public surface is its selection hooks. The networks
 * dialogs and confirms stay off this barrel, reached only through the shell's
 * own dynamic import() (AppDialogs.tsx), so that lazy chunk keeps splitting.
 */
export { useSelect, useSelection } from "./selection"
