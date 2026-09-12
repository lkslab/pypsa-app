/**
 * From the statistics payload to something drawable.
 *
 * The server sends index and column labels as lists of levels and says whether
 * the columns are snapshots, so this file only reshapes — no tuple parsing, no
 * sniffing labels for something date-shaped.
 */
import { useQuery } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { runTask } from "@/lib/api/tasks"
import type { EChartsOption } from "@/components/chart"
import type { ChartBlock, KpiBlock, VizType } from "./blocks"
import { blockTitle, specKey, VIZ_ENGINE } from "./blocks"
import { fetchStat, type TightFrame } from "./stat-batcher"

export interface StatSeries {
  name: string
  /** Last index level, for the carrier colour lookup. */
  carrier: string
  values: (number | null)[]
}

export interface NormalizedStat {
  kind: "categorical" | "timeseries"
  /** x labels: snapshots for a time series, index rows otherwise. */
  categories: string[]
  /** The carrier behind each category, so a single-series chart still colours by carrier. */
  categoryCarriers: string[]
  series: StatSeries[]
}

const joinLevels = (levels: string[]) => levels.join(" · ")
const lastLevel = (levels: string[]) => levels[levels.length - 1] ?? ""

export function normalizeStat(frame: TightFrame): NormalizedStat {
  const index = frame.index ?? []
  const columns = frame.columns ?? []
  const data = frame.data ?? []

  if (frame.columns_kind === "datetime") {
    // Rows are the groups (component, carrier, …), columns are the snapshots.
    return {
      kind: "timeseries",
      categories: columns.map(joinLevels),
      categoryCarriers: [],
      series: index.map((levels, row) => ({
        name: joinLevels(levels),
        carrier: lastLevel(levels),
        values: data[row] ?? [],
      })),
    }
  }

  // One series per column (a network, a scenario, or the lone "value" of a
  // Series), categories along the index.
  return {
    kind: "categorical",
    categories: index.map(joinLevels),
    categoryCarriers: index.map(lastLevel),
    series: columns.map((levels, col) => ({
      name: joinLevels(levels),
      carrier: lastLevel(levels),
      values: data.map((row) => row[col] ?? null),
    })),
  }
}

/** Collapse a statistic to one number for a KPI tile. Unweighted, deliberately. */
export function aggregate(stat: NormalizedStat, agg: KpiBlock["agg"]): number | null {
  const values = stat.series.flatMap((s) => s.values).filter((v): v is number => typeof v === "number")
  if (!values.length) return null
  switch (agg) {
    case "mean":
      return values.reduce((a, b) => a + b, 0) / values.length
    case "max":
      return Math.max(...values)
    case "min":
      return Math.min(...values)
    default:
      return values.reduce((a, b) => a + b, 0)
  }
}

export function buildOption(
  stat: NormalizedStat,
  viz: VizType,
  colorFor: (carrier: string) => string,
): EChartsOption {
  const stacked = stat.series.length > 1

  if (stat.kind === "timeseries") {
    const type = viz === "bar" ? "bar" : "line"
    return {
      tooltip: { trigger: "axis" },
      legend: stacked ? { type: "scroll", bottom: 0 } : undefined,
      grid: { left: 56, right: 16, top: 16, bottom: stacked ? 54 : 40 },
      xAxis: { type: "time" },
      yAxis: { type: "value" },
      dataZoom: [{ type: "inside" }, { type: "slider", height: 14, bottom: stacked ? 26 : 4 }],
      series: stat.series.map((s) => ({
        name: s.name,
        type,
        stack: viz === "area" || (viz === "bar" && stacked) ? "total" : undefined,
        areaStyle: viz === "area" ? {} : undefined,
        showSymbol: false,
        itemStyle: s.carrier ? { color: colorFor(s.carrier) } : undefined,
        lineStyle: s.carrier ? { color: colorFor(s.carrier) } : undefined,
        data: stat.categories.map((c, i) => [c, s.values[i]]),
      })),
    }
  }

  const single = stat.series.length === 1
  return {
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: single ? undefined : { type: "scroll", bottom: 0 },
    grid: { left: 64, right: 16, top: 16, bottom: single ? 56 : 54 },
    xAxis: {
      type: "category",
      data: stat.categories,
      axisLabel: { rotate: stat.categories.length > 6 ? 30 : 0, hideOverlap: true },
    },
    yAxis: { type: "value" },
    series: stat.series.map((s) => ({
      name: s.name,
      type: viz === "line" ? "line" : "bar",
      stack: !single && viz !== "line" ? "total" : undefined,
      areaStyle: viz === "area" ? {} : undefined,
      itemStyle: !single && s.carrier ? { color: colorFor(s.carrier) } : undefined,
      data: single
        ? s.values.map((v, i) => ({
            value: v,
            itemStyle: { color: colorFor(stat.categoryCarriers[i] ?? "") },
          }))
        : s.values,
    })),
  }
}

export interface PlotlyFigure {
  data: unknown[]
  layout: Record<string, unknown>
}

/** The numbers behind a chart or KPI block, batched with everything else mounting now. */
export function useStatQuery(networkIds: string[], block: ChartBlock | KpiBlock, enabled = true) {
  return useQuery<NormalizedStat>({
    queryKey: ["stat", networkIds, specKey(block)],
    queryFn: async () =>
      normalizeStat(await fetchStat(networkIds, block.statistic, block.parameters ?? {})),
    enabled: enabled && networkIds.length > 0,
    staleTime: 10 * 60_000,
    retry: false,
  })
}

/** A figure the server drew, for the viz types echarts does not cover. */
export function usePlotQuery(networkIds: string[], block: ChartBlock, enabled = true) {
  return useQuery<PlotlyFigure>({
    queryKey: ["plot", networkIds, block.viz, specKey(block)],
    queryFn: async () => {
      const result = await runTask<{ data?: PlotlyFigure }>(
        `Plot: ${blockTitle(block)}`,
        async () =>
          unwrap(
            await api.POST("/api/v1/plots/generate", {
              body: {
                network_ids: networkIds,
                statistic: block.statistic,
                plot_type: block.viz,
                parameters: block.parameters ?? {},
              },
            }),
          ),
      )
      if (!result?.data) throw new Error("Plot task returned no data")
      return result.data
    },
    enabled: enabled && networkIds.length > 0,
    staleTime: 10 * 60_000,
    retry: false,
  })
}

export const engineOf = (viz: VizType) => VIZ_ENGINE[viz]
