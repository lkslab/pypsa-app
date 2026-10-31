/** The chart read: one inline definition, drawn fresh by the server as a typed payload. */
import { useQuery } from "@tanstack/react-query"
import { api, ApiError, unwrap, type ChartDefinition } from "@/lib/api/client"
import { keys } from "./keys"

/**
 * One definition rendered against a project's current records; a 404 or 422 is definitive and not retried.
 */
export function useChartRender(projectId: string | undefined, definition: ChartDefinition | null) {
  return useQuery({
    queryKey: keys.chartRender(projectId, definition),
    queryFn: async () =>
      unwrap(await api.POST("/api/v1/charts/render", { body: { project_id: projectId!, definition: definition! } })),
    enabled: !!projectId && !!definition,
    retry: (count, error) => !(error instanceof ApiError && [404, 422].includes(error.status)) && count < 1,
  })
}
