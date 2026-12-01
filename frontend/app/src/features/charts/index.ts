/**
 * The chart feature: `ChartView` posts a definition to the stateless render route and compiles the typed
 * payload into an ECharts option; `ChartPill` and `ChartFrame` wrap it for a report node or chat part.
 */
export { ChartView } from "./ChartView"
export { fileStateText } from "./fileState"
export { isInputPayload, type InputPayload } from "./input"
/**
 * The scene converter's helpers: the compiler and style symbols `features/map/scene.ts` reads. This is
 * the hand-off point for #823, which gives the converter its own home.
 */
export { categoryColors, cellStep } from "./compilers/grid"
export {
  POINT_MIN_RADIUS_PX,
  lineWidths,
  nameOf,
  numberProp,
  type Feature,
} from "./compilers/geometry"
export { formatQuantity, quantityParts } from "./compilers/format"
export { valueScale, visibleUnit, type Scale } from "./compilers/maps"
export { INK } from "./compilers/theme"
export { formatLonLat } from "./compilers/tooltip"
export type { PayloadOf } from "./compilers/types"
export { chartStyle, type ChartStyle } from "./style"
export {
  ChartPill,
  CHART_PILL_HOVER_REVEAL_CLASSES,
  CHART_PILL_ROOT_CLASSES,
  type ChartPillActions,
} from "./ChartPill"
export { WIDTH_CLASSES, type WidthClass } from "./width"
export { ChartFrame } from "./ChartFrame"
export { ChartNotes } from "./ChartNotes"
export { CHART_ATTRS, definitionFromAttrs, type ChartFrameAttrs } from "./attrs"
export { useBoxSize } from "./slot-size"
