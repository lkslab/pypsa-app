import { queryClient } from "@/lib/api/query-client"
import { api, ApiError, type TaskQueuedResponse, type TaskStatusResponse } from "./client"
import { keys } from "./queries/keys"

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

const MAX_POLL_FAILURES = 10

/**
 * Queue a backend task and poll its status until it settles.
 *
 * Resolves with the task result only when state === SUCCESS and the result
 * itself does not report status === "error" (the backend can succeed the
 * background task while the operation failed).
 */
export async function runTask<T = unknown>(
  queue: () => Promise<TaskQueuedResponse>,
  timeoutMs = 30 * 60_000,
): Promise<T> {
  const queued = await queue()
  // A freshly queued task should show in the popover badge without waiting
  // for an unrelated refetch.
  queryClient.invalidateQueries({ queryKey: keys.tasks() })

  const giveUp = (msg: string) => new ApiError(504, msg)

  try {
    let interval = 1000
    let pollFailures = 0
    const deadline = Date.now() + timeoutMs
    for (;;) {
      await sleep(interval)
      interval = Math.min(interval * 1.5, 3000)
      if (Date.now() > deadline) throw giveUp("Task timed out waiting for result")

      let status: TaskStatusResponse
      try {
        const res = await api.GET("/api/v1/tasks/status/{task_id}", {
          params: { path: { task_id: queued.task_id } },
        })
        // A 200 with an empty body leaves both undefined, so the absent body
        // has to be caught here - reading status.state below would throw
        // past the retry.
        if (res.error !== undefined || res.data === undefined) {
          throw res.error ?? new Error("empty task status") // transient poll failure, retried below
        }
        status = res.data
      } catch {
        if (++pollFailures >= MAX_POLL_FAILURES) throw giveUp("Lost contact with task")
        continue
      }
      pollFailures = 0

      // REVOKED is a cancelled task: terminal, and never coming back with a result.
      if (status.state === "FAILURE" || status.state === "REVOKED") {
        const reason = status.state === "REVOKED" ? "Task was cancelled" : "Task failed"
        throw new ApiError(500, status.error ?? reason)
      }
      if (status.state === "SUCCESS") {
        const result = status.result as { status?: string; message?: string; error?: string } | null
        if (result && result.status === "error") {
          const msg = result.message ?? result.error ?? "Task reported an error"
          throw new ApiError(500, msg)
        }
        return status.result as T
      }
    }
  } finally {
    queryClient.invalidateQueries({ queryKey: keys.tasks() })
  }
}
