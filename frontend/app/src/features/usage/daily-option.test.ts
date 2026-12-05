import { describe, expect, it } from "vitest"
import type { DailyUsage } from "@/lib/api/types"
import { chartPalette } from "@/features/charts"
import { dailyUsageOption } from "./daily-option"

const palette = chartPalette({ carriers: {}, networks: [] }, false)
const day = (d: string, meter: DailyUsage["meter"], amount: number): DailyUsage => ({
  day: d,
  meter,
  amount,
  quantity: 1,
})

const parts = (o: ReturnType<typeof dailyUsageOption>) => ({
  x: (o.xAxis as { data: string[] }).data,
  series: o.series as { name: string; stack: string; data: number[] }[],
  y: o.yAxis as { axisLabel: { formatter: (v: number) => string } },
})

describe("dailyUsageOption", () => {
  it("has one category per day, honouring February and leap years", () => {
    expect(parts(dailyUsageOption([], "2026-02", "EUR", palette)).x).toHaveLength(28)
    expect(parts(dailyUsageOption([], "2028-02", "EUR", palette)).x).toHaveLength(29)
    expect(parts(dailyUsageOption([], "2026-12", "EUR", palette)).x).toHaveLength(31)
  })

  it("zero-fills days and stacks one series per meter in meter order", () => {
    const { series, x } = parts(
      dailyUsageOption(
        [
          day("2026-12-02", "exec", 1),
          day("2026-12-02", "llm", 5_000_000),
          day("2026-12-31", "llm", 2),
        ],
        "2026-12",
        "EUR",
        palette,
      ),
    )
    expect(series.map((s) => s.name)).toEqual(["Assistant", "Tool calls"])
    expect(series.every((s) => s.stack === "spend")).toBe(true)
    expect(series[0].data).toHaveLength(x.length)
    expect(series[0].data[0]).toBe(0)
    expect(series[0].data[1]).toBe(5_000_000)
    expect(series[0].data[30]).toBe(2)
  })

  it("keeps each meter's colour when another meter has no rows", () => {
    const colour = (o: ReturnType<typeof dailyUsageOption>) =>
      (o.series as { name: string; itemStyle: { color: string } }[]).map((s) => [
        s.name,
        s.itemStyle.color,
      ])
    const full = colour(
      dailyUsageOption(
        [day("2026-12-02", "llm", 1), day("2026-12-02", "compute", 1)],
        "2026-12",
        "EUR",
        palette,
      ),
    )
    const noLlm = colour(
      dailyUsageOption([day("2026-12-02", "compute", 1)], "2026-12", "EUR", palette),
    )
    expect(noLlm[0]).toEqual(full[1])
    expect(noLlm[0][1]).toBe(palette.theme.categorical[1])
  })

  it("formats the value axis as money", () => {
    const { y } = parts(dailyUsageOption([], "2026-12", "EUR", palette))
    expect(y.axisLabel.formatter(2_500_000)).toBe("2.50 EUR")
  })
})
