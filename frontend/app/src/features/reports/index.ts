/**
 * The reports domain's public surface: the tab and the tab strip's menu. The
 * shell's report confirms are only ever reached through AppDialogs.tsx's own
 * dynamic import() and stay off this barrel so that lazy chunk keeps splitting.
 */
export { default as ReportTab } from "./ReportTab"
export { ReportsMenu } from "./ReportsMenu"
