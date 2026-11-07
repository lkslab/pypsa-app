/**
 * The assistant's LLM configuration, the instance-wide connection and its
 * curated model catalogue.
 */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { api, unwrap } from "../client"
import type { AgentConnectionTestRequest, AgentLLMSettingsUpdate, AgentModelUpdate } from "../types"
import { authKeys } from "./auth"
import { showApiError, type ReadOptions } from "./shared"

export const settingsKeys = {
  agentLLM: () => ["settings", "agent-llm"],
  agentModels: () => ["settings", "agent-models"],
}

/** The assistant's LLM config. */
export const agentLLMSettingsQuery = () =>
  queryOptions({
    queryKey: settingsKeys.agentLLM(),
    queryFn: async ({ signal }) => unwrap(await api.GET("/api/v1/settings/agent-llm", { signal })),
    staleTime: 60_000,
  })

export function useAgentLLMSettings(opts?: ReadOptions) {
  return useQuery({ ...agentLLMSettingsQuery(), ...opts })
}

/**
 * Save the assistant's LLM config. A null field clears its DB override. The
 * version query carries the agent capability, so it is invalidated too and the
 * chat UI appears once a model is configured, without a reload.
 */
export function useUpdateAgentLLMSettings() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AgentLLMSettingsUpdate) =>
      unwrap(await api.PUT("/api/v1/settings/agent-llm", { body })),
    onSuccess: () => {
      toast.success("Assistant settings saved")
      // The settings form itself reflects the saved values once it refetches.
      qc.invalidateQueries({ queryKey: settingsKeys.agentLLM() })
      // A base URL change drops every curated model and a key change re-probes the
      // starred one, so the table must reload too.
      qc.invalidateQueries({ queryKey: settingsKeys.agentModels() })
      qc.invalidateQueries({ queryKey: authKeys.version() })
    },
    onError: showApiError,
  })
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
      qc.invalidateQueries({ queryKey: settingsKeys.agentLLM() })
      qc.invalidateQueries({ queryKey: settingsKeys.agentModels() })
      qc.invalidateQueries({ queryKey: authKeys.version() })
    },
    onError: showApiError,
  })
}
