/**
 * The runs domain's public surface is the runs list page, the chip other
 * domains embed, and run-completion notices. The run tab is reached only
 * through the workspace's own dynamic import (components/shell/editor-content.ts),
 * and the shell's run confirms stay off this barrel too, reached only through
 * the shell's own dynamic import() (AppDialogs.tsx), so those lazy chunks keep
 * splitting.
 */
export { default as RunsListPage } from "./RunsListPage"
export { RunChip } from "./RunChip"
export { useRunCompletionNotices } from "./use-run-notices"
