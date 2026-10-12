/**
 * The plot registry's render routes: one spec (`renderPlot`) or up to
 * `MAX_BATCH_SPECS` in one call (`renderPlotBatch`). Both are synchronous,
 * no task polling, unlike statistics. Plain async functions rather than
 * hooks: `features/reports/plot-data.tsx`'s `PlotDataProvider` calls these
 * from its own microtask-collection queue, and `usePlotRender` wraps the
 * result behind `useQuery` for the cache.
 *
 * `usePlotKinds` is the registry's discovery payload, one kind's worth of
 * chart types and param fields per plot the client can build a control for
 * (`ParamsPopover`). It never changes within a running instance, so it
 * caches like other reference data (`useUserBackends`).
 */
import { useQuery } from "@tanstack/react-query"
import {
  api,
  unwrap,
  type PlotBatchResponse,
  type PlotBatchSpec,
  type PlotKindsResponse,
  type PlotRenderRequest,
  type PlotRenderResponse,
} from "../client"
import { keys } from "./keys"

/** The backend's own cap on one `/plots/batch` request (`MAX_BATCH_SPECS`). */
export const MAX_BATCH_SPECS = 30

export async function renderPlotBatch(projectId: string, specs: PlotBatchSpec[]): Promise<PlotBatchResponse> {
  return unwrap(await api.POST("/api/v1/plots/batch", { body: { project_id: projectId, specs } }))
}

export async function renderPlot(spec: PlotRenderRequest): Promise<PlotRenderResponse> {
  return unwrap(await api.POST("/api/v1/plots/render", { body: spec }))
}

export function usePlotKinds() {
  return useQuery<PlotKindsResponse>({
    queryKey: keys.plotKinds(),
    queryFn: async () => unwrap(await api.GET("/api/v1/plots/kinds")),
    staleTime: 5 * 60_000,
  })
}
