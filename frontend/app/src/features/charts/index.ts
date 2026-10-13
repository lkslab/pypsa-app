/**
 * Charts as inline definitions, drawn live. `ChartView` renders a definition for a project
 * (`useChartRender` posts it to the stateless render route, binding the spec for the theme
 * and width), `parseChartAttrs` and `parseChartDirective` convert between a definition and its
 * `::chart{...}` directive.
 */
export { ChartView } from "./ChartView"
export { chartStyle } from "./chart-style"
export { ChartNotes } from "./ChartNotes"
export { CHART_ATTRS, parseChartAttrs, parseChartDirective } from "./definition"
export type { ChartDefinition, ChartDirectiveParse, ChartFrameAttrs, ParsedChart } from "./definition"
export { useChartRender } from "./queries"
