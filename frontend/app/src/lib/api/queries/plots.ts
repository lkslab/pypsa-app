/**
 * The plot registry's render routes: one spec (`renderPlot`) or up to
 * `MAX_BATCH_SPECS` in one call (`renderPlotBatch`). Both are synchronous —
 * no task polling, unlike statistics. Plain async functions rather than
 * hooks: `features/reports/plot-data.tsx`'s `PlotDataProvider` calls these
 * from its own microtask-collection queue, and `usePlotRender` wraps the
 * result behind `useQuery` for the cache.
 */
import {
  api,
  unwrap,
  type PlotBatchResponse,
  type PlotBatchSpec,
  type PlotRenderRequest,
  type PlotRenderResponse,
} from "../client"

/** The backend's own cap on one `/plots/batch` request (`MAX_BATCH_SPECS`). */
export const MAX_BATCH_SPECS = 30

export async function renderPlotBatch(specs: PlotBatchSpec[]): Promise<PlotBatchResponse> {
  return unwrap(await api.POST("/api/v1/plots/batch", { body: { specs } }))
}

export async function renderPlot(spec: PlotRenderRequest): Promise<PlotRenderResponse> {
  return unwrap(await api.POST("/api/v1/plots/render", { body: spec }))
}
