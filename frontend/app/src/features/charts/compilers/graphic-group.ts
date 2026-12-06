/** A render hook's own graphic group, kept across redraws and option swaps. */
import type { ECharts, GraphicComponentOption } from "echarts"

let drawn = 0

/** Whether `graphic` (a chart's current graphic option) holds an element of this id. */
function holds(graphic: unknown, id: string): boolean {
  return (Array.isArray(graphic) ? graphic : []).some((component) =>
    ((component as { elements?: { id?: unknown }[] }).elements ?? []).some((e) => e.id === id),
  )
}

/**
 * ECharts fails to create or replace a graphic id it removed before, and to remove one that a
 * fresh option (`setOption(option, true)`) already dropped. A resize runs the old hook's cleanup
 * and the new hook's draw in that order, so a fixed id threw. Here every draw takes a new id under
 * `prefix` (the children name theirs after it), and the last group is removed only while the
 * chart still holds it.
 */
export function graphicGroup(chart: ECharts, prefix: string) {
  let id: string | null = null
  const held = (): boolean => id !== null && holds(chart.getOption().graphic, id)
  return {
    /** Draws `children(id)` as the group, in place of the last one. */
    draw(children: (id: string) => GraphicComponentOption[]): void {
      const last = held() ? id : null
      id = `${prefix}~${++drawn}`
      chart.setOption({
        graphic: [
          ...(last ? [{ id: last, $action: "remove" as const }] : []),
          { type: "group", id, children: children(id) },
        ],
      })
    },
    /** Takes the group off the chart, if the chart still holds it. */
    remove(): void {
      if (!chart.isDisposed() && held()) chart.setOption({ graphic: [{ id, $action: "remove" }] })
      id = null
    },
  }
}
