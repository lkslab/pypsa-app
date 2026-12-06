import { init } from "echarts"
import { expect, it } from "vitest"
import { graphicGroup } from "./graphic-group"

it("replaces the stored children on redraw and removes them on cleanup", () => {
  const chart = init(null, null, { renderer: "svg", ssr: true, width: 100, height: 100 })
  try {
    const group = graphicGroup(chart, "overlay")
    const draw = () => group.draw((id) => [{ type: "text", id: `${id}-label` }])
    const ids = () => {
      const graphic = chart.getOption().graphic as { elements: { id: string }[] }[]
      return graphic[0].elements.map(({ id }) => id)
    }
    draw()
    const previous = ids()
    expect(previous).toHaveLength(2)
    draw()
    expect(ids()).toHaveLength(2)
    expect(ids().some((id) => previous.includes(id))).toBe(false)
    group.remove()
    expect(ids()).toEqual([])
  } finally {
    chart.dispose()
  }
})
