/** The chart read: one inline definition, rendered fresh by the server. */
import { useQuery } from "@tanstack/react-query"
import { api, ApiError, unwrap } from "@/lib/api/client"
import { keys } from "@/lib/api/queries/keys"
import { definitionKey, type ChartDefinition } from "./definition"

/**
 * One definition drawn against a project's current records. A 404 (a network
 * path is no record) and a 422 (the definition is refused) are definitive
 * answers, so they are not retried; the error's message is the server's detail.
 */
export function useChartRender(projectId: string | undefined, definition: ChartDefinition | null) {
  return useQuery({
    queryKey: keys.chartRender(projectId, definition ? definitionKey(definition) : undefined),
    queryFn: async () =>
      unwrap(
        await api.POST("/api/v1/charts/render", {
          body: {
            project_id: projectId!,
            source: definition!.source,
            form: definition!.form ?? null,
            facet: definition!.facet ?? null,
            query: definition!.query,
            networks: definition!.networks,
          },
        }),
      ),
    enabled: !!projectId && !!definition,
    retry: (count, error) => !(error instanceof ApiError && [404, 422].includes(error.status)) && count < 1,
  })
}
