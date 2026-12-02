/**
 * useRunJobs: polls at the run's cadence while live, and catches the final
 * job rows a finalize step writes on the render where `live` flips to false,
 * without waiting for a remount.
 */
import { act, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  RUN,
  RUN_JOBS,
  apiRequests,
  recordInvalidations,
  renderAppHook,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import {
  useCancelRun,
  useDeleteRun,
  useRun,
  useRunConfigDeviations,
  useRunJobs,
  useRunConsoleLines,
} from "./runs"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/runs/r1/jobs", RUN_JOBS)
})

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

afterEach(() => {
  vi.useRealTimers()
})

describe("useRunJobs", () => {
  it("fetches the run's jobs once when not live", async () => {
    const { result } = renderAppHook(() => useRunJobs("r1", false), { stub: http })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http)).toHaveLength(1)
    expect(apiRequests(http).at(-1)).toMatchObject({ method: "GET", path: "/api/v1/runs/r1/jobs" })
    expect(result.current.data).toEqual(RUN_JOBS)
  })

  it("polls every 5s while live", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(() => useRunJobs("r1", true), { stub: http })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http)).toHaveLength(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(apiRequests(http)).toHaveLength(2)
  })

  it("refetches exactly once when live flips to terminal", async () => {
    const { result, rerender } = renderAppHook(({ live }) => useRunJobs("r1", live), {
      stub: http,
      initialProps: { live: true },
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http)).toHaveLength(1)

    rerender({ live: false })
    await waitFor(() => expect(apiRequests(http)).toHaveLength(2))

    // Settled: no further request follows the one refetch.
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(apiRequests(http)).toHaveLength(2)
  })

  it("does not fetch without an id", () => {
    const { result } = renderAppHook(() => useRunJobs(undefined, false), { stub: http })

    expect(result.current.fetchStatus).toBe("idle")
    expect(apiRequests(http)).toHaveLength(0)
  })
})

describe("useRun", () => {
  it("fetches the run once", async () => {
    http.route("/api/v1/runs/r1", RUN)
    const { result } = renderAppHook(() => useRun("r1"), { stub: http })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual(RUN)
  })

  it("does not retry a 404 - a deleted run is a definitive answer, not a transient error", async () => {
    http.route("/api/v1/runs/r1", { detail: "not found" }, 404)
    const { result } = renderAppHook(() => useRun("r1", { throwOnError: false }), { stub: http })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(apiRequests(http)).toHaveLength(1)
  })
})

describe("useRunConfigDeviations", () => {
  it("answers null on a 404, so no deviations is data", async () => {
    http.route("/api/v1/runs/r1/config/deviations", { detail: "none" }, 404)
    const { result } = renderAppHook(() => useRunConfigDeviations("r1"), { stub: http })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toBeNull()
  })

  it("still fails on a server error", async () => {
    http.route("/api/v1/runs/r1/config/deviations", { detail: "boom" }, 500)
    const { result } = renderAppHook(() => useRunConfigDeviations("r1", { throwOnError: false }), {
      stub: http,
    })

    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})

describe("useDeleteRun", () => {
  it("mirrors the network delete, admin branch included", async () => {
    http.route("/api/v1/admin/runs/r1", { message: "Run deleted" })
    const { result, client } = renderAppHook(() => useDeleteRun(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate({ id: "r1", admin: true })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)?.path).toBe("/api/v1/admin/runs/r1")
    expect(keys(invalidated)).toEqual([`["runs"]`, `["admin","runs"]`])
  })
})

describe("useCancelRun", () => {
  it("POSTs the cancel and refreshes the list and the run", async () => {
    http.route("/api/v1/runs/r1/cancel", { message: "Run cancelled" })
    const { result, client } = renderAppHook(() => useCancelRun(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate("r1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({
      method: "POST",
      path: "/api/v1/runs/r1/cancel",
    })
    // A cancelled run changes status in the admin list as much as in the owner's.
    expect(keys(invalidated)).toEqual([`["runs"]`, `["admin","runs"]`, `["run","r1"]`])
  })
})

describe("useRunConsoleLines", () => {
  it("loads the whole tagged console as json, with no line cap", async () => {
    const lines = Array.from({ length: 6000 }, (_, i) => ({
      n: i + 1,
      text: `line ${i}`,
      job: null,
      error: false,
    }))
    http.route("/api/v1/runs/r1/logs", lines)
    const { result } = renderAppHook(() => useRunConsoleLines("r1", true), { stub: http })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual(lines)
    expect(apiRequests(http).at(-1)?.url).toContain("format=json")
  })

  it("does not fetch while disabled", () => {
    renderAppHook(() => useRunConsoleLines("r1", false), { stub: http })
    expect(apiRequests(http)).toHaveLength(0)
  })
})
