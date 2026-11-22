/** The chart read: one inline definition, drawn fresh by the server as a typed payload. */
import { queryOptions, useQuery } from "@tanstack/react-query"
import { api, unwrapSchema } from "../client"
import { ApiError } from "../errors"
import type { ChartDefinition, ChartRenderResponse } from "../types"
import type { DoorErrorBody } from "../workdir-download"
import { gated, type ReadOptions } from "./shared"

export const chartKeys = {
  /** One inline definition's render, keyed on the request body as sent. */
  render: (projectId: string | undefined, definition: ChartDefinition | null, version?: string) => [
    "chart-render",
    projectId,
    definition,
    ...(version === undefined ? [] : [version]),
  ],
}

/**
 * One definition rendered against a project's current records; a 404 or 422 is definitive and not retried.
 */
export const chartRenderQuery = (
  projectId: string | undefined,
  definition: ChartDefinition | null,
  version?: string,
) =>
  queryOptions({
    queryKey: chartKeys.render(projectId, definition, version),
    queryFn: async ({ signal }): Promise<ChartRenderResponse> =>
      unwrapSchema<ChartRenderResponse>(
        await api.POST("/api/v1/charts/render", {
          signal,
          body: { project_id: projectId!, definition: definition! },
        }),
      ),
    enabled: !!projectId && !!definition,
  })

/** How often a render re-asks while its file is still filling to the hub. */
const FILL_POLL_MS = 3000

/** The files door's answer when a render's file is not present, null for any other error. */
export function fileState(error: unknown): DoorErrorBody | null {
  if (!(error instanceof ApiError) || typeof error.body.state !== "string") return null
  return error.body as unknown as DoorErrorBody
}

export function useChartRender(
  projectId: string | undefined,
  definition: ChartDefinition | null,
  opts?: ReadOptions,
  /** A board's version, part of the key so a changed board draws afresh. */
  version?: string,
) {
  const query = chartRenderQuery(projectId, definition, version)
  return useQuery({
    ...query,
    // A file state is the door's answer (a 4xx, never retried), and only a filling file is asked again.
    refetchInterval: (q) => (fileState(q.state.error)?.state === "filling" ? FILL_POLL_MS : false),
    ...gated(query, opts),
  })
}
