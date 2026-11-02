/**
 * The reports domain's public surface is the tab. The shell's report confirms
 * stay off this barrel, reached only through shell/AppDialogs.tsx's own dynamic
 * import(), so that lazy chunk keeps splitting.
 */
export { default as ReportTab } from "./ReportTab"
export { useInsertTarget } from "./report-editors"
