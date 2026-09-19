/**
 * Background tasks: the caller's own queued work, polled while any row is
 * still running. Mirrors runs.ts's conditional-poll pattern.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap, type TaskListResponse } from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

export function isRunningTaskState(s: string): boolean {
  return s === "PENDING" || s === "PROGRESS"
}

export function useTasks(enabled = true) {
  return useQuery<TaskListResponse>({
    queryKey: keys.tasks(),
    queryFn: async () => unwrap(await api.GET("/api/v1/tasks/")),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 5000,
    refetchInterval: (query) =>
      (query.state.data?.data ?? []).some((t) => isRunningTaskState(t.state)) ? 5000 : false,
  })
}

export function useCancelTask() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (task_id: string) =>
      unwrap(await api.POST("/api/v1/tasks/{task_id}/cancel", { params: { path: { task_id } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.tasks() })
    },
    onError: showApiError,
  })
}
