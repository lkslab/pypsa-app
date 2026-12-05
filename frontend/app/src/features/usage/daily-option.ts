import type { EChartsOption } from "@/components/chart"
import {
  categoryAxisChrome,
  tooltipCard,
  valueAxisChrome,
  type ChartPalette,
} from "@/features/charts"
import type { DailyUsage } from "@/lib/api/types"
import { formatMoney } from "@/lib/format"
import { METERS, meterColor, meterLabel } from "./meters"

function daysIn(month: string): number {
  const [year, m] = month.split("-").map(Number)
  return new Date(Date.UTC(year, m, 0)).getUTCDate()
}

/** One stacked bar per day of `month`, a series per meter that has spend, the axis in money. Pure. */
export function dailyUsageOption(
  daily: DailyUsage[],
  month: string,
  currency: string,
  palette: ChartPalette,
): EChartsOption {
  const count = daysIn(month)
  const days = Array.from({ length: count }, (_, i) => String(i + 1))
  const series = METERS.filter((meter) => daily.some((d) => d.meter === meter)).map((meter) => {
    const data = new Array<number>(count).fill(0)
    for (const d of daily) {
      if (d.meter !== meter) continue
      const index = Number(d.day.slice(8, 10)) - 1
      if (index >= 0 && index < count) data[index] += d.amount
    }
    return {
      type: "bar" as const,
      name: meterLabel(meter),
      stack: "spend",
      data,
      itemStyle: { color: meterColor(meter, palette.theme) },
    }
  })
  const money = (micros: number) => formatMoney(micros, currency)
  return {
    backgroundColor: "transparent",
    grid: { left: 8, right: 8, top: 12, bottom: 4, containLabel: true },
    tooltip: {
      ...tooltipCard(palette.theme),
      trigger: "axis",
      valueFormatter: (value) => money(Number(value)),
    },
    xAxis: {
      type: "category",
      data: days,
      ...categoryAxisChrome(palette.theme),
    },
    yAxis: {
      type: "value",
      ...valueAxisChrome(palette.theme),
      axisLabel: {
        ...valueAxisChrome(palette.theme).axisLabel,
        formatter: money,
      },
    },
    series,
  }
}
