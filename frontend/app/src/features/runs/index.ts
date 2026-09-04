/**
 * The runs domain's public surface: the two routed pages, the chip other domains
 * embed, the run form type, and run-completion notices. The run-creation dialog
 * and the shell's run confirms are only ever reached through the shell's own
 * dynamic import() (AppDialogs.tsx) and stay off this barrel so that lazy chunk
 * keeps splitting.
 */
export { default as RunsListPage } from "./RunsListPage"
export { default as RunDetailPage } from "./RunDetailPage"
export { RunChip } from "./RunChip"
export type { RunForm } from "./run-form"
export { useRunCompletionNotices } from "./use-run-notices"
