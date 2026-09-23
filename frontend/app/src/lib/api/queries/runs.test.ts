/**
 * useRunJobs: polls at the run's cadence while live, and catches the final
 * job rows a finalize step writes on the render where `live` flips to false,
 * without waiting for a remount.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { RUN, RUN_JOBS, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { useRun, useRunJobs } from "./runs"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/runs/r1/jobs", RUN_JOBS)
})

afterEach(() => {
  vi.useRealTimers()
})

describe("useRunJobs", () => {
  it("fetches the run's jobs once when not live", async () => {
    const client = testQueryClient()
    const { result } = renderHook(() => useRunJobs("r1", false), { wrapper: wrapper(client) })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.requests).toHaveLength(1)
    expect(http.last()).toMatchObject({ method: "GET", path: "/api/v1/runs/r1/jobs" })
    expect(result.current.data).toEqual(RUN_JOBS)
  })

  it("polls every 5s while live", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const client = testQueryClient()
    const { result } = renderHook(() => useRunJobs("r1", true), { wrapper: wrapper(client) })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.requests).toHaveLength(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(http.requests).toHaveLength(2)
  })

  it("refetches exactly once when live flips to terminal", async () => {
    const client = testQueryClient()
    const { result, rerender } = renderHook(({ live }) => useRunJobs("r1", live), {
      wrapper: wrapper(client),
      initialProps: { live: true },
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.requests).toHaveLength(1)

    rerender({ live: false })
    await waitFor(() => expect(http.requests).toHaveLength(2))

    // Settled: no further request follows the one refetch.
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(http.requests).toHaveLength(2)
  })

  it("does not fetch without an id", () => {
    const client = testQueryClient()
    const { result } = renderHook(() => useRunJobs(undefined, false), { wrapper: wrapper(client) })

    expect(result.current.fetchStatus).toBe("idle")
    expect(http.requests).toHaveLength(0)
  })
})

describe("useRun", () => {
  it("fetches the run once", async () => {
    const client = testQueryClient()
    http.route("/api/v1/runs/r1", RUN)
    const { result } = renderHook(() => useRun("r1"), { wrapper: wrapper(client) })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual(RUN)
  })

  it("does not retry a 404 - a deleted run is a definitive answer, not a transient error", async () => {
    const client = testQueryClient()
    http.route("/api/v1/runs/r1", { detail: "not found" }, 404)
    const { result } = renderHook(() => useRun("r1"), { wrapper: wrapper(client) })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(http.requests).toHaveLength(1)
  })
})
