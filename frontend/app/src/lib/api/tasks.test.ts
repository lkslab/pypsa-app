/**
 * runTask is the polling loop behind every background operation — network
 * import, statistics, plot generation. Its branches are the ones a user only
 * meets on a bad day: a flaky poll, a lost backend, a Celery task that succeeds
 * while the operation inside it failed.
 */
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useTaskStore } from "@/stores/tasks"
import { ApiError, type TaskQueuedResponse, type TaskStatusResponse } from "./client"
import { runTask } from "./tasks"

vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>()
  return { ...actual, api: { GET: vi.fn() } }
})
const { api } = await import("./client")
const get = vi.mocked(api.GET) as unknown as ReturnType<typeof vi.fn>

const queued: TaskQueuedResponse = { task_id: "t1" } as TaskQueuedResponse
const queue = () => Promise.resolve(queued)

/** One poll response, in the shape openapi-fetch returns. */
const reply = (status: Partial<TaskStatusResponse>) => ({
  data: { state: "PENDING", ...status } as TaskStatusResponse,
  error: undefined,
})

const task = () => useTaskStore.getState().tasks.t1

beforeEach(() => {
  vi.useFakeTimers()
  useTaskStore.setState({ tasks: {} })
  get.mockReset()
})

/** Let the loop run: each iteration awaits a sleep, so drive both together. */
const settle = async (promise: Promise<unknown>) => {
  const result = promise.then(
    (v) => ({ ok: true as const, v }),
    (e) => ({ ok: false as const, e }),
  )
  for (let i = 0; i < 40; i++) {
    await vi.advanceTimersByTimeAsync(3000)
  }
  return result
}

describe("runTask", () => {
  it("registers the task so the tasks tool can show it", async () => {
    get.mockResolvedValue(reply({ state: "SUCCESS", result: { id: "n1" } }))
    await settle(runTask("Upload grid.nc", queue))
    expect(task()).toMatchObject({ id: "t1", label: "Upload grid.nc", state: "SUCCESS" })
    expect(task().finishedAt).toBeDefined()
  })

  it("resolves with the task result once it succeeds", async () => {
    get.mockResolvedValue(reply({ state: "SUCCESS", result: { network_id: "n9" } }))
    const outcome = await settle(runTask<{ network_id: string }>("Import", queue))
    expect(outcome).toEqual({ ok: true, v: { network_id: "n9" } })
  })

  it("reports progress from each poll", async () => {
    get
      .mockResolvedValueOnce(reply({ state: "PROGRESS", current: 3, total: 10, message: "reading" }))
      .mockResolvedValue(reply({ state: "SUCCESS", result: {} }))
    await settle(runTask("Import", queue))
    expect(get).toHaveBeenCalled()
  })

  it("fails when the task itself fails", async () => {
    get.mockResolvedValue(reply({ state: "FAILURE", error: "bad netcdf" }))
    const outcome = await settle(runTask("Import", queue))
    expect(outcome.ok).toBe(false)
    expect((outcome as { e: ApiError }).e.message).toBe("bad netcdf")
    expect(task()).toMatchObject({ state: "FAILURE" })
  })

  it("treats a succeeded task carrying an error result as a failure", async () => {
    // The backend can complete the Celery task while the operation inside failed.
    get.mockResolvedValue(reply({ state: "SUCCESS", result: { status: "error", message: "no buses" } }))
    const outcome = await settle(runTask("Import", queue))
    expect(outcome.ok).toBe(false)
    expect((outcome as { e: ApiError }).e.message).toBe("no buses")
    expect(task()).toMatchObject({ state: "FAILURE", error: "no buses" })
  })

  it("rides out transient poll failures", async () => {
    get
      .mockRejectedValueOnce(new Error("network blip"))
      .mockRejectedValueOnce(new Error("network blip"))
      .mockResolvedValue(reply({ state: "SUCCESS", result: { ok: true } }))
    const outcome = await settle(runTask("Import", queue))
    expect(outcome).toEqual({ ok: true, v: { ok: true } })
  })

  it("gives up after too many consecutive poll failures", async () => {
    get.mockRejectedValue(new Error("backend gone"))
    const outcome = await settle(runTask("Import", queue))
    expect(outcome.ok).toBe(false)
    expect((outcome as { e: ApiError }).e.status).toBe(504)
    expect(task()).toMatchObject({ state: "FAILURE", error: "Lost contact with Import" })
  })

  it("gives up once the deadline passes", async () => {
    get.mockResolvedValue(reply({ state: "PROGRESS" }))
    const outcome = await settle(runTask("Import", queue, 2000))
    expect(outcome.ok).toBe(false)
    expect((outcome as { e: ApiError }).e.message).toContain("timed out")
  })

  it("settles a cancelled task instead of polling to the deadline", async () => {
    // The backend revokes a cancelled Celery task; REVOKED is terminal and no
    // result is ever coming, so the awaiting caller must not wait 30 minutes.
    get.mockResolvedValue(reply({ state: "REVOKED" }))
    const outcome = await settle(runTask("Import", queue))
    expect(outcome.ok).toBe(false)
    expect((outcome as { e: ApiError }).e.message).toBe("Task was cancelled")
    expect(task()).toMatchObject({ state: "REVOKED" })
    expect(task().finishedAt).toBeDefined()
  })

  it("retries a 200 that carries no body rather than throwing past the retry", async () => {
    get
      .mockResolvedValueOnce({ data: undefined, error: undefined })
      .mockResolvedValue(reply({ state: "SUCCESS", result: { ok: true } }))
    const outcome = await settle(runTask("Import", queue))
    expect(outcome).toEqual({ ok: true, v: { ok: true } })
  })

  it("shows the task while the queue call is still in flight", async () => {
    // Queueing a file import is the upload itself, so waiting for a task_id
    // before showing anything would leave the tasks tool empty for minutes.
    get.mockResolvedValue(reply({ state: "SUCCESS", result: { ok: true } }))
    let release: (q: TaskQueuedResponse) => void = () => {}
    const deferred = new Promise<TaskQueuedResponse>((r) => (release = r))

    const running = runTask("Upload grid.nc", () => deferred)
    const inFlight = Object.values(useTaskStore.getState().tasks)
    expect(inFlight).toHaveLength(1)
    expect(inFlight[0]).toMatchObject({ label: "Upload grid.nc", state: "PENDING" })

    release(queued)
    const outcome = await settle(running)
    expect(outcome).toEqual({ ok: true, v: { ok: true } })
    // The placeholder is replaced, not accumulated.
    expect(Object.values(useTaskStore.getState().tasks)).toHaveLength(1)
    expect(task()).toMatchObject({ id: "t1", state: "SUCCESS" })
  })

  it("records a task that never queued, so a failed start is still visible", async () => {
    const failing = () => Promise.reject(new ApiError(403, "read-only"))
    const outcome = await settle(runTask("Import", failing))
    expect(outcome.ok).toBe(false)
    const entries = Object.values(useTaskStore.getState().tasks)
    expect(entries).toHaveLength(1)
    expect(entries[0]).toMatchObject({ state: "FAILURE", error: "read-only" })
  })
})
