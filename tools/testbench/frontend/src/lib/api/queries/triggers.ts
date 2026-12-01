/** The Triggers page's queries and mutations. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap, type Settings, type Trigger, type TriggerIn } from "@/lib/api/client"
import { keys } from "./keys"

export const BATCH_POLL_MS = 5000

/** The editable fields of a row, i.e. the body a PUT carries. */
export function toTriggerIn(trigger: Trigger): TriggerIn {
  return {
    name: trigger.name,
    kind: trigger.kind,
    schedule: trigger.schedule,
    pr_number: trigger.pr_number,
    kinds: trigger.kinds,
    tier: trigger.tier,
    only_names: trigger.only_names,
    trials: trigger.trials,
    until: trigger.until,
    reuse: trigger.reuse,
    aa: trigger.aa,
    token_cap: trigger.token_cap,
    eur_cap: trigger.eur_cap,
    enabled: trigger.enabled,
  }
}

const isActive = (b: { state: string }) => b.state === "queued" || b.state === "running"

/** The trigger rows carry last_batch/last_state, so they poll while any batch is queued or running. */
export function useTriggers() {
  const qc = useQueryClient()
  return useQuery({
    queryKey: keys.triggers(),
    queryFn: async () => unwrap(await api.GET("/api/triggers")),
    refetchInterval: () => (qc.getQueryData<{ state: string }[]>(keys.batches())?.some(isActive) ? BATCH_POLL_MS : false),
  })
}

/** Every batch, refetched every 5 s while any is queued or running. */
export function useBatches() {
  return useQuery({
    queryKey: keys.batches(),
    queryFn: async () => unwrap(await api.GET("/api/batches")),
    refetchInterval: (query) =>
      query.state.data?.some(isActive) ? BATCH_POLL_MS : false,
  })
}

export function useSettings() {
  return useQuery({
    queryKey: keys.settings(),
    queryFn: async () => unwrap(await api.GET("/api/settings")),
  })
}

/** Whether `TESTBENCH_REPO_URL` and `TESTBENCH_REPO_TOKEN` are set on the console. */
export function usePrAccess() {
  return useQuery({
    queryKey: keys.prAccess(),
    queryFn: async () => unwrap(await api.GET("/api/pr-access")) as Record<string, boolean>,
  })
}

export function useCreateTrigger() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: TriggerIn) => unwrap(await api.POST("/api/triggers", { body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.triggers() }),
  })
}

export function useUpdateTrigger() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, body }: { id: number; body: TriggerIn }) =>
      unwrap(await api.PUT("/api/triggers/{trigger_id}", { params: { path: { trigger_id: id } }, body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.triggers() }),
  })
}

export function useDeleteTrigger() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      // 204 has no body, which `unwrap` treats as broken, so check the status here.
      const result = await api.DELETE("/api/triggers/{trigger_id}", { params: { path: { trigger_id: id } } })
      if (!result.response.ok) unwrap({ error: result.error, response: result.response })
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.triggers() }),
  })
}

/** Queues a batch for the trigger regardless of schedule or the unchanged check. */
export function useRunTrigger() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) =>
      unwrap(await api.POST("/api/triggers/{trigger_id}/run", { params: { path: { trigger_id: id } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.batches() })
      qc.invalidateQueries({ queryKey: keys.triggers() })
    },
  })
}

export function useCancelBatch() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (batch: string) =>
      unwrap(await api.POST("/api/batches/{batch}/cancel", { params: { path: { batch } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.batches() })
      qc.invalidateQueries({ queryKey: keys.triggers() })
    },
  })
}

export function useSaveSettings() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: Settings) => unwrap(await api.PUT("/api/settings", { body })),
    onSuccess: (data) => qc.setQueryData(keys.settings(), data),
  })
}
