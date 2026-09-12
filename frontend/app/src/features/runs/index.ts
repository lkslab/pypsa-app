/**
 * The runs domain's public surface is the two routed pages, the chip other
 * domains embed, and run-completion notices. The shell's run confirms stay off
 * this barrel, reached only through the shell's own dynamic import()
 * (AppDialogs.tsx), so that lazy chunk keeps splitting.
 */
export { default as RunsListPage } from "./RunsListPage"
export { default as RunDetailPage } from "./RunDetailPage"
export { RunChip } from "./RunChip"
export { useRunCompletionNotices } from "./use-run-notices"
