/**
 * The runs domain's public surface is the runs list page, the chip other
 * domains embed, run-completion notices, and the dockable runs pane plus its
 * auto-open hook. The run tab is reached only through the workspace's own
 * dynamic import (components/shell/editor-content.ts), and the shell's run
 * confirms stay off this barrel too, reached only through the shell's own
 * dynamic import() (AppDialogs.tsx), so those lazy chunks keep splitting.
 */
export { default as RunsListPage } from "./RunsListPage"
export { RunChip } from "./RunChip"
export { useRunCompletionNotices } from "./use-run-notices"
export { RunsPane } from "./RunsPane"
export { useAutoOpenRunsPane } from "./use-auto-open-pane"
// Re-exported for the sidebar and ProjectOverview, alongside its own store.
export { openRunInPane } from "@/stores/workspace-layout"
