/**
 * Chart canvas heights per the report page's width classes (Global
 * Constraints). Fixed, not responsive to content, a chart's height never
 * shifts as its data changes, only as its width class or stacking does.
 */

export type WidthClass = "full" | "2/3" | "1/2" | "1/3"

/** Width classes selectable inside a row, `full` is the only one valid
 * outside one, so it's never listed here. Shared by `PlotNodeView`'s and
 * `FigureNodeView`'s own row-membership check. */
export const WIDTH_CLASSES: readonly WidthClass[] = ["2/3", "1/2", "1/3"]

export const CHART_HEIGHTS: Record<WidthClass, number> = {
  full: 420,
  "2/3": 380,
  "1/2": 340,
  "1/3": 280,
}

/** Canvas/placeholder sizing for `sizing: "aspect"` mounts (chat charts), in
 *  place of a `chartHeight` pixel value. Shared by `PlotChart` and `FigureChart`. */
export const CHART_ASPECT_CLASSES = "aspect-4/3 min-h-60"

/**
 * A stacked `1/3` chart (its row collapsed to one column below 640px) draws
 * at the `1/2` height instead of its own 280px, at full column width a
 * third-width chart's own height reads as cramped. Every other width class
 * keeps its own height whether stacked or not.
 */
export function chartHeight(width: WidthClass, stacked: boolean): number {
  if (stacked && width === "1/3") return CHART_HEIGHTS["1/2"]
  return CHART_HEIGHTS[width]
}
