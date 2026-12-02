import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import {
  breakAtHyphens,
  categoryAxis,
  clampHeight,
  goesHorizontal,
  GRID_LEFT,
  grid,
  niceBounds,
  tiltInset,
  timeAxis,
  valueAxis,
} from "./axes"
import { axisScale } from "../format"

describe("breakAtHyphens", () => {
  it("breaks a hyphenated word at the hyphen when it would not fit the label width", () => {
    expect(breakAtHyphens("Combined-Cycle Gas", 66, 11)).toBe("Combined-\nCycle Gas")
    expect(breakAtHyphens("Combined-Cycle Gas", 200, 11)).toBe("Combined-Cycle Gas")
    expect(breakAtHyphens("Open-Cycle Gas", 66, 11)).toBe("Open-Cycle Gas")
    expect(breakAtHyphens("Biomass-to-liquid", 78, 11)).toBe("Biomass-to-\nliquid")
    expect(breakAtHyphens("Combined-Cycle Gas", undefined, 11)).toBe("Combined-Cycle Gas")
  })
})

describe("goesHorizontal", () => {
  it("flips past six categories or on a long label, never for time", () => {
    expect(goesHorizontal(["a", "b", "c", "d", "e", "f"], false)).toBe(false)
    expect(goesHorizontal(["a", "b", "c", "d", "e", "f", "g"], false)).toBe(true)
    expect(goesHorizontal(["a label of nineteen c"], false)).toBe(true)
    expect(goesHorizontal(["a", "b", "c", "d", "e", "f", "g"], true)).toBe(false)
  })
})

describe("niceBounds", () => {
  it("rounds outward to a 1-2-5 step", () => {
    expect(niceBounds(0, 7.3)).toEqual({ min: 0, max: 8, interval: 2 })
    expect(niceBounds(-12, 95)).toEqual({ min: -50, max: 100, interval: 50 })
    expect(niceBounds(3, 3)).toEqual({ min: 3, max: 4, interval: 1 })
    expect(niceBounds(0, 0)).toEqual({ min: 0, max: 0.2, interval: 0.2 })
  })
})

describe("clampHeight", () => {
  it("keeps a height between 240 and 960", () => {
    expect(clampHeight(10)).toBe(240)
    expect(clampHeight(500.4)).toBe(500)
    expect(clampHeight(5000)).toBe(960)
  })
})

describe("tilted category labels", () => {
  const names = ["Bremen Converter", "Kiel", "Hamburg", "Lübeck"]
  const axis = categoryAxis(names, chartTheme(false), {
    horizontal: false,
    plotWidth: 300,
    label: (id) => id,
  })

  it("tilts at a narrow plot width", () => {
    const label = axis.axisLabel as { rotate?: number; width?: number }
    expect(label.rotate).toBe(30)
    expect(label.width).toBe(110)
  })

  it("leaves the first label's leftward extent inside the canvas", () => {
    const label = axis.axisLabel as { width: number }
    const inset = tiltInset(names, 300)
    const overhang =
      Math.cos(Math.PI / 6) * Math.min(label.width, names[0].length * 11 * 0.55) -
      300 / names.length / 2
    expect(inset).toBeGreaterThanOrEqual(overhang)
    expect(grid({ horizontal: false, legendHeight: 0, leftInset: inset }).left).toBe(
      Math.max(GRID_LEFT, inset),
    )
  })

  it("sizes the inset from the first label, not the full tilt width", () => {
    expect(tiltInset(["Gas", ...names.slice(1)], 300)).toBe(0)
    expect(tiltInset(["Bremen Converter", ...names.slice(1)], 300)).toBeGreaterThan(0)
  })

  it("asks for no extra room when the labels sit flat", () => {
    expect(tiltInset(names, 640)).toBe(0)
  })
})

describe("axis chrome by type", () => {
  const theme = chartTheme(false)

  it("gives category and time axes the spine and no split lines", () => {
    const category = categoryAxis(["a", "b"], theme, { label: (id) => id, horizontal: false })
    for (const axis of [category, timeAxis(theme)]) {
      expect(axis.axisLine).toMatchObject({
        show: true,
        lineStyle: { color: theme.ink, width: 1.4 },
      })
      expect(axis.axisTick).toMatchObject({ length: 3.6 })
      expect(axis.splitLine).toEqual({ show: false })
      expect(axis.axisLabel).toMatchObject({ color: theme.muted, fontSize: 11 })
    }
  })

  it("gives a value axis the pale grid at 0.86 and no line or ticks, muted labels and name", () => {
    for (const horizontal of [false, true]) {
      const axis = valueAxis(axisScale(5, "MW"), theme, { horizontal })
      expect(axis.axisLine).toEqual({ show: false })
      expect(axis.axisTick).toEqual({ show: false })
      expect(axis.splitLine).toMatchObject({
        show: true,
        lineStyle: { color: theme.pale, width: 0.86 },
      })
      expect(axis.axisLabel).toMatchObject({ color: theme.muted, fontSize: 11 })
      expect(axis.nameTextStyle).toMatchObject({ color: theme.muted, fontSize: 11 })
    }
  })
})
