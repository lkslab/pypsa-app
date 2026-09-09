/**
 * The assistant's LLM configuration.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { api, unwrap, type AgentLLMSettingsUpdate } from "../client"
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
      qc.invalidateQueries({ queryKey: keys.version() })
    },
    onError: showApiError,
  })
}
