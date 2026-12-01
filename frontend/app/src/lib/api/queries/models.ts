/** The model registry: the registered models a project can be bound to, and the default. */
import { queryOptions, useQuery } from "@tanstack/react-query"
import { api, unwrap } from "../client"
import type { ReadOptions } from "./shared"

export const modelKeys = {
  list: () => ["models"],
}

export const modelsQuery = () =>
  queryOptions({
    queryKey: modelKeys.list(),
    queryFn: async ({ signal }) => unwrap(await api.GET("/api/v1/models/", { signal })),
    staleTime: 60_000,
  })

/** The registered models and `default_model`, the id a project created without one falls back to. */
export function useModels(opts?: ReadOptions) {
  return useQuery({ ...modelsQuery(), ...opts })
}
