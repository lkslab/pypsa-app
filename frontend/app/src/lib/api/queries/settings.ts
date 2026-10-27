/**
 * The assistant's LLM configuration, the instance-wide connection and its
 * curated model catalogue.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import {
  api,
  unwrap,
  type AgentConnectionTestRequest,
  type AgentDecisionTestRequest,
  type AgentLLMSettingsUpdate,
  type AgentModelUpdate,
} from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

/** The assistant's LLM config. */
export function useAgentLLMSettings() {
  return useQuery({
    queryKey: keys.agentLLMSettings(),
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/agent-llm")),
    staleTime: 60_000,
  })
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
      qc.invalidateQueries({ queryKey: keys.agentLLMSettings() })
      // A base URL change drops every curated model and a key change re-probes the
      // starred one, so the table must reload too.
      qc.invalidateQueries({ queryKey: keys.agentModels() })
      qc.invalidateQueries({ queryKey: keys.version() })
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

/** Ask the decision endpoint one question without saving anything, so nothing is invalidated and no toast is raised. */
export function useTestAgentDecision() {
  return useMutation({
    mutationFn: async (body: AgentDecisionTestRequest) =>
      unwrap(await api.POST("/api/v1/settings/agent-llm/decision-test", { body })),
    onError: showApiError,
  })
}

/**
 * The endpoint's model catalogue merged with the curated rows. Requests a
 * refresh, so the first settings-page open and the refresh button
 * fetch the endpoint and bootstrap an empty table; plain reads never do.
 */
export function useAgentModels() {
  return useQuery({
    queryKey: keys.agentModels(),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/settings/agent-models", { params: { query: { refresh: true } } }),
      ),
    staleTime: 60_000,
  })
}

/** Enable, disable or star one model. */
export function useUpdateAgentModel() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AgentModelUpdate) =>
      unwrap(await api.PATCH("/api/v1/settings/agent-models", { body })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.agentLLMSettings() })
      qc.invalidateQueries({ queryKey: keys.agentModels() })
      qc.invalidateQueries({ queryKey: keys.version() })
    },
    onError: showApiError,
  })
}
