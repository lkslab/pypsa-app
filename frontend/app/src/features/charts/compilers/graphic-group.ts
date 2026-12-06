/** A render hook's own graphic group, kept across redraws and option swaps. */
import type { ECharts, GraphicComponentOption } from "echarts"

let drawn = 0

/**
 * ECharts fails to create or replace a graphic id it removed before, and to remove one that a
 * fresh option (`setOption(option, true)`) already dropped. A resize runs the old hook's cleanup
 * and the new hook's draw in that order, so a fixed id threw. Here every draw takes a new id under
 * `prefix` (the children name theirs after it), and the group and its flattened children are removed only
 * while the chart still holds them.
 */
export function graphicGroup(chart: ECharts, prefix: string) {
  let parent: string | undefined
  let childIds: string[] = []
  const removeOption = (id: string) => ({ id, $action: "remove" as const })
  const removeChildren = () => {
    if (parent === undefined) return []
    const graphic = chart.getOption().graphic as { elements?: { id?: string }[] }[] | undefined
    const held = new Set(
      graphic?.flatMap((component) => component.elements?.map((e) => e.id) ?? []),
    )
    const children = childIds.filter((id) => held.has(id)).map(removeOption)
    // ECharts removes a parent's rendered descendants immediately, so flush
    // child removals before sending the parent removal to the view.
    if (children.length) chart.setOption({ graphic: children })
    return held.has(parent) ? [removeOption(parent)] : []
  }
  return {
    /** Draws `children(id)` as the group, in place of the last one. */
    draw(children: (id: string) => GraphicComponentOption[]): void {
      const id = `${prefix}~${++drawn}`
      const elements = children(id)
      chart.setOption({
        graphic: [...removeChildren(), { type: "group", id, children: elements }],
      })
      parent = id
      childIds = elements.flatMap((e) => (typeof e.id === "string" ? [e.id] : []))
    },
    /** Takes the group and its children off the chart, if they are still held. */
    remove(): void {
      if (!chart.isDisposed()) {
        const graphic = removeChildren()
        if (graphic.length) chart.setOption({ graphic })
      }
      parent = undefined
      childIds = []
    },
  }
}
