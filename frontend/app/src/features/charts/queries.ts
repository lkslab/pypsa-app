/** The stored-chart reads: one chart rendered, and a project's chart list. */
import { useQuery } from "@tanstack/react-query"
import { api, ApiError, unwrap } from "@/lib/api/client"
import { keys } from "@/lib/api/queries/keys"

/** One canonical id form (lowercase hex, no dashes), so chat and report share a cache entry. */
const canonicalId = (id: string | undefined) => id?.replaceAll("-", "").toLowerCase()

/**
 * One chart with its rendered spec. A 404 (chart or one of its networks gone)
 * and a 422 (the recipe refuses these params) are definitive answers, so they
 * are not retried; the error's message is the server's own detail.
 */
export function useChart(chartId: string | undefined) {
  return useQuery({
    queryKey: keys.chart(canonicalId(chartId)),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/charts/{chart_id}", { params: { path: { chart_id: chartId! } } })),
    enabled: !!chartId,
    retry: (count, error) => !(error instanceof ApiError && [404, 422].includes(error.status)) && count < 1,
  })
}

/** A project's charts, newest first. */
export function useProjectCharts(projectId: string | undefined) {
  return useQuery({
    queryKey: keys.projectCharts(projectId),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/projects/{project_id}/charts", { params: { path: { project_id: projectId! } } })),
    enabled: !!projectId,
  })
}
