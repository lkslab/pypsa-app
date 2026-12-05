/**
 * The chart feature: `ChartView` posts a definition to the stateless render route and compiles the typed
 * payload into an ECharts option; `ChartPill` and `ChartFrame` wrap it for a report node or chat part.
 */
export { ChartView } from "./ChartView"
export { fileStateText } from "./fileState"
export { isMapPayload, type MapPayload } from "./input"
export { formatQuantity, quantityParts } from "./format"
export { categoryAxisChrome, tooltipCard, valueAxisChrome } from "./compilers/theme"
export { chartPalette, type ChartPalette } from "./palette"
export {
  ChartPill,
  CHART_PILL_HOVER_REVEAL_CLASSES,
  CHART_PILL_ROOT_CLASSES,
  type ChartPillActions,
} from "./ChartPill"
export { WIDTH_CLASSES, type WidthClass } from "./width"
export { ChartFrame } from "./ChartFrame"
export { ChartNotes } from "./ChartNotes"
export { CHART_ATTRS, chartDirective, definitionFromAttrs, type ChartFrameAttrs } from "./attrs"
export { useBoxSize } from "./slot-size"
export { AdjustPrompt } from "./AdjustPrompt"
export { adjustMessage, type AdjustTarget } from "./adjust"
