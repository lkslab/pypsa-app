/**
 * The runs domain's public surface is the runs list page, the chip other
 * domains embed and run-completion notices. RunPage is reached only through
 * EditorArea's own dynamic import, and the shell's run confirms stay off this barrel too, reached
 * only through the shell's own dynamic import() (AppDialogs.tsx), so those
 * lazy chunks keep splitting.
 */
export { default as RunsListPage } from "./RunsListPage"
export { RunChip } from "./RunChip"
export { useRunCompletionNotices } from "./use-run-notices"
