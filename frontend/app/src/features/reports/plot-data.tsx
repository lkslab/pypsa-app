/**
 * `PlotDataProvider`: the one batching context every plot node view under a
 * report mounts inside (see `ReportTab.tsx`). The actual batching machinery
 * and the `usePlotRender` hook that reads from it live in `plot-render.ts`
 * (import it from there directly) — split out the same way `load-echarts.ts`
 * splits out of `EChart.tsx`, since fast-refresh only works when a component
 * file exports nothing else, not even a re-export.
 */
import { useRef, type ReactNode } from "react"
import { createBatcher, PlotBatchContext, type BatchPlot } from "./plot-render"

export function PlotDataProvider({ children }: { children: ReactNode }) {
  const batcher = useRef<BatchPlot | null>(null)
  batcher.current ??= createBatcher()
  return <PlotBatchContext.Provider value={batcher.current}>{children}</PlotBatchContext.Provider>
}
