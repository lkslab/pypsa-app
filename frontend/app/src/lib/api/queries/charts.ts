/** The chart read: one inline definition, drawn fresh by the server as a typed payload. */
import { queryOptions, useQuery } from "@tanstack/react-query"
import { api, unwrap } from "../client"
import type { ChartDefinition } from "../types"
import { gated, type ReadOptions } from "./shared"

export const chartKeys = {
  /** One inline definition's render, keyed on the request body as sent. */
  render: (projectId: string | undefined, definition: ChartDefinition | null) => [
    "chart-render",
    projectId,
    definition,
  ],
}

/**
 * One definition rendered against a project's current records; a 404 or 422 is definitive and not retried.
 */
export const chartRenderQuery = (
  projectId: string | undefined,
  definition: ChartDefinition | null,
) =>
  queryOptions({
    queryKey: chartKeys.render(projectId, definition),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.POST("/api/v1/charts/render", {
          signal,
          body: { project_id: projectId!, definition: definition! },
        }),
      ),
    enabled: !!projectId && !!definition,
  })

export function useChartRender(
  projectId: string | undefined,
  definition: ChartDefinition | null,
  opts?: ReadOptions,
) {
  const query = chartRenderQuery(projectId, definition)
  return useQuery({ ...query, ...gated(query, opts) })
}
