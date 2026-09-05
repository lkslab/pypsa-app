/**
 * The reports domain's public surface is the tab and the tab strip's menu.
 * The shell's report confirms stay off this barrel, reached only through
 * AppDialogs.tsx's own dynamic import(), so that lazy chunk keeps splitting.
 */
export { default as ReportTab } from "./ReportTab"
export { ReportsMenu } from "./ReportsMenu"
