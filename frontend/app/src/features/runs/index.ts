/**
 * The runs domain's public surface is the two routed pages, the chip other
 * domains embed, the run form type, and run-completion notices. The
 * run-creation dialog and the shell's run confirms stay off this barrel,
 * reached only through the shell's own dynamic import() (AppDialogs.tsx), so
 * that lazy chunk keeps splitting.
 */
export { default as RunsListPage } from "./RunsListPage"
export { default as RunDetailPage } from "./RunDetailPage"
export { RunChip } from "./RunChip"
export type { RunForm } from "./run-form"
export { useRunCompletionNotices } from "./use-run-notices"
