import { useTaskStore } from "@/stores/tasks"
import { api, ApiError, type TaskQueuedResponse, type TaskStatusResponse } from "./client"

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

const MAX_POLL_FAILURES = 10

/** Counter, not a timestamp: the stat batcher fires several runTask calls in one tick. */
let localSeq = 0

/**
 * Queue a backend task and poll its status until it settles.
 * Registers progress in the task store so the Tasks tool can show it.
 *
 * Resolves with the task result only when state === SUCCESS and the result
 * itself does not report status === "error" (the backend can succeed the
 * background task while the operation failed).
 */
export async function runTask<T = unknown>(
  label: string,
  queue: () => Promise<TaskQueuedResponse>,
  timeoutMs = 30 * 60_000,
): Promise<T> {
  const store = useTaskStore.getState()
  const startedAt = Date.now()

  // Queueing a multipart upload takes as long as the upload does, so stand in
  // for the real task until the backend hands us its id.
  const localId = `local-${++localSeq}`
  store.upsert({ id: localId, label, state: "PENDING", startedAt })

  let queued: TaskQueuedResponse
  try {
    queued = await queue()
  } catch (e) {
    store.patch(localId, {
      state: "FAILURE",
      error: e instanceof Error ? e.message : String(e),
      finishedAt: Date.now(),
    })
    throw e
  }

  // New entry in before the placeholder goes out: a dip to zero active tasks
  // would re-arm the workbench auto-reveal.
  store.upsert({ id: queued.task_id, label, state: "PENDING", startedAt })
  store.remove(localId)

  const giveUp = (msg: string) => {
    store.patch(queued.task_id, { state: "FAILURE", error: msg, finishedAt: Date.now() })
    return new ApiError(504, msg)
  }

  let interval = 1000
  let pollFailures = 0
  const deadline = Date.now() + timeoutMs
  for (;;) {
    await sleep(interval)
    interval = Math.min(interval * 1.5, 3000)
    if (Date.now() > deadline) throw giveUp(`${label} timed out waiting for result`)

    let status: TaskStatusResponse
    try {
      const res = await api.GET("/api/v1/tasks/status/{task_id}", {
        params: { path: { task_id: queued.task_id } },
      })
      // A 200 with an empty body leaves both undefined, so the absent body has to
      // be caught here — reading status.state below would throw past the retry.
      if (res.error !== undefined || res.data === undefined) {
        throw res.error ?? new Error("empty task status") // transient poll failure — retried below
      }
      status = res.data
    } catch {
      if (++pollFailures >= MAX_POLL_FAILURES) throw giveUp(`Lost contact with ${label}`)
      continue
    }
    pollFailures = 0

    store.patch(queued.task_id, {
      state: status.state,
      message: status.message,
      current: status.current,
      total: status.total,
      error: status.error,
    })

    // REVOKED is a cancelled task: terminal, and never coming back with a result.
    if (status.state === "FAILURE" || status.state === "REVOKED") {
      const reason = status.state === "REVOKED" ? "Task was cancelled" : "Task failed"
      store.patch(queued.task_id, { finishedAt: Date.now() })
      throw new ApiError(500, status.error ?? reason)
    }
    if (status.state === "SUCCESS") {
      const result = status.result as { status?: string; message?: string; error?: string } | null
      if (result && result.status === "error") {
        const msg = result.message ?? result.error ?? "Task reported an error"
        store.patch(queued.task_id, { state: "FAILURE", error: msg, finishedAt: Date.now() })
        throw new ApiError(500, msg)
      }
      store.patch(queued.task_id, { finishedAt: Date.now() })
      return status.result as T
    }
  }
}
