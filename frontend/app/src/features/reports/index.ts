/**
 * The reports domain's public surface is the tab. The shell's report confirms
 * stay off this barrel, reached only through AppDialogs.tsx's own dynamic
 * import(), so that lazy chunk keeps splitting.
 */
export { default as ReportTab } from "./ReportTab"
export { default as FileTab } from "./FileTab"
export { PlotChart } from "./PlotChart"
export { FigureChart } from "./FigureChart"
export { PlotDataProvider } from "./plot-data"
export {
  ChartPill,
  CHART_PILL_ROOT_CLASSES,
  CHART_PILL_HOVER_REVEAL_CLASSES,
  type ChartPillActions,
} from "./ChartPill"
export { ChartFrame } from "./ChartFrame"
export { useInsertTarget } from "./report-editors"
