/**
 * The project networks listing: polling while an entry converts, and the reads
 * of a record waiting for that listing and keying on its `version`. And the
 * upload's success toast.
 */
import { act, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { afterEach, describe, expect, it, vi } from "vitest"
import {
  EMPTY_SOURCE_VALUES,
  NETWORK_ENTRY,
  apiRequests,
  recordInvalidations,
  renderAppHook,
  stubFetch,
  toasts,
} from "@/test/query-harness"
import { ApiError } from "@/lib/api/errors"
import type { SourceEntry, Step } from "@/lib/api/types"
import {
  networkKeys,
  useDeleteNetwork,
  useMapValues,
  useNetworkDetail,
  useProjectNetworks,
  useUploadNetwork,
} from "./networks"

const LIST = "/api/v1/projects/p1/networks"
const listing = (...data: (typeof NETWORK_ENTRY)[]) => ({ data })

afterEach(() => {
  vi.useRealTimers()
})

describe("useProjectNetworks", () => {
  it("polls every 2s while any entry is converting and stops once none is", async () => {
    const http = stubFetch()
    let call = 0
    http.route(LIST, () => {
      call += 1
      return listing(
        call < 3 ? { ...NETWORK_ENTRY, state: "converting", version: null } : NETWORK_ENTRY,
      )
    })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(() => useProjectNetworks("p1"), { stub: http })
    await waitFor(() => expect(result.current.data?.data[0].state).toBe("converting"))
    expect(call).toBe(1)
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(call).toBe(2))
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(result.current.data?.data[0].state).toBe("ready"))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(call).toBe(3)
  })

  it("does not poll a settled listing", async () => {
    const http = stubFetch()
    http.route(
      LIST,
      listing(NETWORK_ENTRY, { ...NETWORK_ENTRY, path: "x.nc", state: "failed", error: "bad" }),
    )
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(() => useProjectNetworks("p1"), { stub: http })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(http.requests.filter((r) => r.path === LIST)).toHaveLength(1)
  })
})

describe("version-gated record reads", () => {
  const DETAIL = "/api/v1/projects/p1/networks/detail"
  const PATH = NETWORK_ENTRY.path

  it("waits for the listing before fetching the detail", async () => {
    const http = stubFetch()
    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(LIST, async () => {
      await gate
      return listing(NETWORK_ENTRY)
    })
    http.route(DETAIL, { name: "base" }, 200)
    const { result, client } = renderAppHook(() => useNetworkDetail("p1", PATH), { stub: http })
    await waitFor(() => expect(http.requests.some((r) => r.path === LIST)).toBe(true))
    expect(result.current.fetchStatus).toBe("idle")
    expect(http.requests.some((r) => r.path === DETAIL)).toBe(false)

    release()
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(client.getQueryData(networkKeys.detail("p1", PATH, "v1"))).toEqual({ name: "base" })
  })

  it("fetches again under a new key when the listing's version changes", async () => {
    const http = stubFetch()
    let version = "v1"
    http.route(LIST, () => listing({ ...NETWORK_ENTRY, version }))
    http.route(DETAIL, () => ({ name: `base-${version}` }))
    const { result, client } = renderAppHook(
      () => ({ detail: useNetworkDetail("p1", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.detail.data).toEqual({ name: "base-v1" }))

    version = "v2"
    await act(() => result.current.listing.refetch())
    await waitFor(() => expect(result.current.detail.data).toEqual({ name: "base-v2" }))
    expect(http.requests.filter((r) => r.path === DETAIL)).toHaveLength(2)
    expect(client.getQueryData(networkKeys.detail("p1", PATH, "v1"))).toBeUndefined()
  })

  it("keeps the detail disabled when the listing fails", async () => {
    const http = stubFetch()
    http.route(LIST, { detail: "boom" }, 500)
    http.route(DETAIL, { name: "base" }, 200)
    const { result } = renderAppHook(() => useNetworkDetail("p1", PATH, { throwOnError: false }), {
      stub: http,
    })
    await waitFor(() => expect(http.requests.some((r) => r.path === LIST)).toBe(true))
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)))
    expect(result.current.fetchStatus).toBe("idle")
    expect(http.requests.some((r) => r.path === DETAIL)).toBe(false)
  })
})

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("useDeleteNetwork", () => {
  const deleted = () => {
    const http = stubFetch()
    http.route(LIST, { message: "Network deleted" }, 200)
    return http
  }

  it("DELETEs the record by path inside its project", async () => {
    const http = deleted()
    const { result } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    result.current.mutate({ projectId: "p1", path: "networks/n1.record" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const request = apiRequests(http).at(-1)
    expect(request?.method).toBe("DELETE")
    expect(request?.path).toBe(LIST)
    expect(request?.url).toContain("path=networks%2Fn1.record")
  })

  it("refreshes the project's listing", async () => {
    const http = deleted()
    const { result, client } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate({ projectId: "p1", path: "n1" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["project-networks","p1"]`])
  })

  it("resets the artifact's detail query so an active read refetches", async () => {
    const http = deleted()
    const { result, client } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", path: "n1" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(reset).toHaveBeenCalledWith({ queryKey: networkKeys.record("p1", "n1") })
  })

  it("surfaces the server's detail as an ApiError, toasts it and does not invalidate", async () => {
    const http = stubFetch()
    http.route(LIST, { detail: "Network is locked" }, 409)
    const { result, client } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate({ projectId: "p1", path: "n1" })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(ApiError)
    expect((result.current.error as ApiError).message).toBe("Network is locked")
    expect(invalidated).toEqual([])
    expect(toasts()).toEqual([{ kind: "error", message: "Network is locked" }])
  })

  it("does not reset on failure", async () => {
    const http = stubFetch()
    http.route(LIST, { detail: "nope" }, 500)
    const { result, client } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", path: "n1" })
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(reset).not.toHaveBeenCalled()
  })
})

describe("useUploadNetwork", () => {
  const UPLOADED = { path: "networks/grid.nc", state: "converting", name: "grid", origin: "upload" }
  const UPLOAD_URL = "/api/v1/projects/p9/networks/upload-url"

  it("invalidates the listing once after the POST, reports it as received and does not navigate", async () => {
    const http = stubFetch()
    http.route(UPLOAD_URL, UPLOADED, 202)
    const { result, client } = renderAppHook(
      () => ({ hook: useUploadNetwork(), location: useLocation() }),
      { stub: http },
    )
    const invalidated = recordInvalidations(client)
    result.current.hook.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["project-networks","p9"]`])
    expect(toasts()).toEqual([
      {
        kind: "success",
        message: "Upload received",
        description: "grid is converting; it appears in the sidebar when ready.",
      },
    ])
    expect(toasts()[0]).not.toHaveProperty("action")
    expect(result.current.location.pathname).toBe("/")
  })

  it("still reports the outcome after the dialog that started it is gone", async () => {
    // The whole non-blocking design rests on this: hook-level callbacks outlive
    // the observer, so closing the dialog mid-upload cannot swallow the result.
    const http = stubFetch()
    http.route(UPLOAD_URL, UPLOADED, 202)
    const { result, unmount } = renderAppHook(() => useUploadNetwork(), { stub: http })
    result.current.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })
    unmount()
    await waitFor(() =>
      expect(toasts()).toEqual([
        {
          kind: "success",
          message: "Upload received",
          description: "grid is converting; it appears in the sidebar when ready.",
        },
      ]),
    )
  })
})

describe("useMapValues", () => {
  const VALUES = "/api/v1/projects/p1/networks/map/values"
  const run = async (source: Pick<SourceEntry, "ref" | "kind">) => {
    const http = stubFetch()
    http.route(LIST, listing())
    http.route(VALUES, () => ({}))
    renderAppHook(() => useMapValues("p1", "n.record", "AC", "bus", source, "all", null), {
      stub: http,
    })
    await waitFor(() => expect(http.requests.some((r) => r.path === VALUES)).toBe(true))
    return new URL(http.requests.find((r) => r.path === VALUES)!.url).searchParams
  }

  it("sends the carrier for a statistic source", async () => {
    const query = await run({ ref: "s:energy_balance", kind: "statistic" })
    expect(query.get("carrier")).toBe("AC")
    expect(query.get("source")).toBe("s:energy_balance")
  })

  it("omits the carrier for an attribute source", async () => {
    const query = await run({ ref: "a:Bus.v_nom", kind: "attribute" })
    expect(query.has("carrier")).toBe(false)
    expect(query.get("source")).toBe("a:Bus.v_nom")
  })

  it("keeps the previous frame as a placeholder across a step change and drops it across a source change", async () => {
    const http = stubFetch()
    const frame = { ...EMPTY_SOURCE_VALUES, members: ["b1"], values: [[1]] }
    http.route(LIST, listing())
    http.route(VALUES, frame)
    const capacity: Pick<SourceEntry, "ref" | "kind"> = {
      ref: "s:optimal_capacity",
      kind: "statistic",
    }
    const { result, rerender } = renderAppHook(
      ({ source, step }: { source: Pick<SourceEntry, "ref" | "kind">; step: Step }) =>
        useMapValues(
          "p1",
          "n.record",
          "AC",
          "bus",
          source,
          step,
          step === "D" ? { start: "a", end: "b" } : null,
        ),
      { stub: http, initialProps: { source: capacity, step: "all" } },
    )
    await waitFor(() => expect(result.current.data).toEqual(frame))

    rerender({ source: capacity, step: "D" })
    expect(result.current.isPlaceholderData).toBe(true)
    expect(result.current.data).toEqual(frame)

    rerender({ source: { ref: "s:installed_capacity", kind: "statistic" }, step: "D" })
    expect(result.current.isPlaceholderData).toBe(false)
    expect(result.current.data).toBeUndefined()
  })
})
