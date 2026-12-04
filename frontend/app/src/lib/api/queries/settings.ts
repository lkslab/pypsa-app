/**
 * The assistant's LLM configuration, the instance-wide connection and its
 * curated model catalogue.
 */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap, unwrapSchema } from "../client"
import { ApiError } from "../errors"
import type {
  AgentConnectionTestRequest,
  AgentModelUpdate,
  InstanceSettingsResponse,
  SettingField,
} from "../types"
import { authKeys } from "./auth"
import { showApiError, type ReadOptions } from "./shared"

export const settingsKeys = {
  instance: () => ["settings", "instance"],
  agentModels: () => ["settings", "agent-models"],
}

/** Probe a connection without saving it, so nothing is invalidated and no toast is raised. */
export function useTestAgentConnection() {
  return useMutation({
    mutationFn: async (body: AgentConnectionTestRequest) =>
      unwrap(await api.POST("/api/v1/settings/agent-llm/test", { body })),
    onError: showApiError,
  })
}

/**
 * The endpoint's model catalogue merged with the curated rows. Requests a
 * refresh, so the first settings-page open and the refresh button
 * fetch the endpoint and bootstrap an empty table; plain reads never do.
 */
export const agentModelsQuery = () =>
  queryOptions({
    queryKey: settingsKeys.agentModels(),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/settings/agent-models", {
          signal,
          params: { query: { refresh: true } },
        }),
      ),
    staleTime: 60_000,
  })

export function useAgentModels(opts?: ReadOptions) {
  return useQuery({ ...agentModelsQuery(), ...opts })
}

/** Enable, disable or star one model. */
export function useUpdateAgentModel() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AgentModelUpdate) =>
      unwrap(await api.PATCH("/api/v1/settings/agent-models", { body })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: settingsKeys.agentModels() })
      qc.invalidateQueries({ queryKey: authKeys.version() })
    },
    onError: showApiError,
  })
}

/** Every instance setting in scope, with its categories in schema order. */
export const instanceSettingsQuery = () =>
  queryOptions({
    queryKey: settingsKeys.instance(),
    queryFn: async ({ signal }) =>
      unwrapSchema<InstanceSettingsResponse>(
        await api.GET("/api/v1/settings/instance", { signal }),
      ),
    staleTime: 60_000,
  })

export function useInstanceSettings(opts?: ReadOptions) {
  return useQuery({ ...instanceSettingsQuery(), ...opts })
}

/** A refused write (422) shows under its control, so only other failures toast. */
function showUnlessRefused(error: unknown) {
  if (error instanceof ApiError && error.status === 422) return
  showApiError(error)
}

/** Refresh the model table, then `/version`, whose capability counts the model the refresh seeds. */
export function useSyncAgentLLM() {
  const qc = useQueryClient()
  return async () => {
    await qc.fetchQuery({ ...agentModelsQuery(), staleTime: 0 }).catch(() => {})
    await qc.invalidateQueries({ queryKey: authKeys.version() })
  }
}

/** `deferSync` leaves the assistant refresh to the caller. */
interface WriteOptions {
  deferSync?: boolean
}

/** Replaces the cached row with the write's answer and stales the capabilities and model table. */
function useFieldMutation<TVars extends WriteOptions | string>(
  request: (vars: TVars) => Promise<SettingField>,
) {
  const qc = useQueryClient()
  const syncAgentLLM = useSyncAgentLLM()
  return useMutation({
    mutationFn: request,
    onSuccess: (field, vars) => {
      qc.setQueryData<InstanceSettingsResponse>(
        settingsKeys.instance(),
        (list) =>
          list && {
            ...list,
            fields: list.fields.map((f) => (f.name === field.name ? field : f)),
          },
      )
      if (field.name.startsWith("agent_llm_")) {
        if (typeof vars === "string" || !vars.deferSync) void syncAgentLLM()
      } else {
        qc.invalidateQueries({ queryKey: authKeys.version() })
      }
    },
    onError: showUnlessRefused,
  })
}

/** Write one setting, where `value: null` clears it like a reset. */
export function useWriteSetting() {
  return useFieldMutation(
    async ({ name, value }: { name: string; value: unknown } & WriteOptions) =>
      unwrapSchema<SettingField>(
        await api.PUT("/api/v1/settings/instance/{name}", {
          params: { path: { name } },
          body: { value: value as never },
        }),
      ),
  )
}

/** Clear one setting's override, by name. */
export function useResetSetting() {
  return useFieldMutation(async (name: string) =>
    unwrapSchema<SettingField>(
      await api.DELETE("/api/v1/settings/instance/{name}", {
        params: { path: { name } },
      }),
    ),
  )
}
