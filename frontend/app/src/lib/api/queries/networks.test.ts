/**
 * The project networks listing: polling while an entry converts, and the cached
 * reads of an entry dropping when its `version` moves. And the upload's success
 * toast.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { EMPTY_SOURCE_VALUES, NETWORK_ENTRY, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import type { SourceEntry, Step } from "@/lib/api/client"
import { keys } from "./keys"
import { useDeleteNetwork, useMapValues, useProjectNetworks, useUploadNetwork } from "./networks"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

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
    const { result } = renderHook(() => useProjectNetworks("p1"), { wrapper: wrapper(testQueryClient()) })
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
    http.route(LIST, listing(NETWORK_ENTRY, { ...NETWORK_ENTRY, path: "x.nc", state: "failed", error: "bad" }))
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderHook(() => useProjectNetworks("p1"), { wrapper: wrapper(testQueryClient()) })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(http.requests.filter((r) => r.path === LIST)).toHaveLength(1)
  })

  it("invalidates an entry's cached reads when its version changes, and only that entry's", async () => {
    const http = stubFetch()
    const other = { ...NETWORK_ENTRY, path: "results/networks/other.record", name: "other" }
    let version = "v1"
    http.route(LIST, () => listing({ ...NETWORK_ENTRY, version }, other))
    const client = testQueryClient()
    const { result } = renderHook(() => useProjectNetworks("p1"), { wrapper: wrapper(client) })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    client.setQueryData(keys.networkDetail("p1", NETWORK_ENTRY.path), { stale: true })
    client.setQueryData(keys.networkDetail("p1", other.path), { stale: true })

    version = "v2"
    await act(() => result.current.refetch())

    expect(client.getQueryState(keys.networkDetail("p1", NETWORK_ENTRY.path))?.isInvalidated).toBe(true)
    expect(client.getQueryState(keys.networkDetail("p1", other.path))?.isInvalidated).toBe(false)
  })

  it("leaves reads alone when the version is unchanged", async () => {
    const http = stubFetch()
    http.route(LIST, listing(NETWORK_ENTRY))
    const client = testQueryClient()
    const { result } = renderHook(() => useProjectNetworks("p1"), { wrapper: wrapper(client) })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    client.setQueryData(keys.networkDetail("p1", NETWORK_ENTRY.path), { fresh: true })
    await act(() => result.current.refetch())
    expect(client.getQueryState(keys.networkDetail("p1", NETWORK_ENTRY.path))?.isInvalidated).toBe(false)
  })
})

describe("useDeleteNetwork", () => {
  it("deletes by path and refreshes the listing", async () => {
    const http = stubFetch()
    http.route(LIST, { message: "Network deleted" }, 200)
    const client = testQueryClient()
    const { result } = renderHook(() => useDeleteNetwork(), { wrapper: wrapper(client) })
    await act(() => result.current.mutateAsync({ projectId: "p1", path: "networks/up.record" }))
    const request = http.requests.at(-1)
    expect(request?.method).toBe("DELETE")
    expect(request?.url).toContain("path=networks%2Fup.record")
  })

  it("resets the artifact's detail query so an active read refetches", async () => {
    const http = stubFetch()
    http.route(LIST, { message: "Network deleted" }, 200)
    const client = testQueryClient()
    const reset = vi.spyOn(client, "resetQueries")
    const { result } = renderHook(() => useDeleteNetwork(), { wrapper: wrapper(client) })
    await act(() => result.current.mutateAsync({ projectId: "p1", path: "networks/up.record" }))
    expect(reset).toHaveBeenCalledWith({ queryKey: keys.networkData("p1", "networks/up.record") })
  })
})

const UPLOADED = { path: "networks/net.nc", state: "converting", name: "net", origin: "upload" }

describe("upload listing refresh", () => {
  it("invalidates the listing once after the POST", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks/upload-url", UPLOADED, 202)
    const client = testQueryClient()
    client.setQueryData(keys.projectNetworks("p1"), { data: [] })
    const invalidate = vi.spyOn(client, "invalidateQueries")
    const { result } = renderHook(() => useUploadNetwork(), { wrapper: wrapper(client) })
    await act(() => result.current.mutateAsync({ url: "https://host/net.nc", projectId: "p1" }))
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: keys.projectNetworks("p1") })
  })
})

describe("upload toast", () => {
  beforeEach(() => {
    vi.mocked(toast.success).mockClear()
  })

  it("reports the upload as received, with no action to open it", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks/upload-url", UPLOADED, 202)
    const { result } = renderHook(() => useUploadNetwork(), { wrapper: wrapper(testQueryClient()) })
    await act(() => result.current.mutateAsync({ url: "https://host/net.nc", projectId: "p1" }))
    const [title, options] = vi.mocked(toast.success).mock.calls[0]
    expect(title).toBe("Upload received")
    expect(options?.description).toBe("net is converting; it appears in the sidebar when ready.")
    expect(options).not.toHaveProperty("action")
  })
})

describe("useMapValues", () => {
  const VALUES = "/api/v1/projects/p1/networks/map/values"
  const run = async (source: Pick<SourceEntry, "ref" | "kind">) => {
    const http = stubFetch()
    http.route(VALUES, () => ({}))
    renderHook(() => useMapValues("p1", "n.record", "AC", "bus", source, "all", null, true), {
      wrapper: wrapper(testQueryClient()),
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
    http.route(VALUES, frame)
    const capacity: Pick<SourceEntry, "ref" | "kind"> = { ref: "s:optimal_capacity", kind: "statistic" }
    const { result, rerender } = renderHook(
      ({ source, step }: { source: Pick<SourceEntry, "ref" | "kind">; step: Step }) =>
        useMapValues("p1", "n.record", "AC", "bus", source, step, step === "D" ? { start: "a", end: "b" } : null, true),
      { wrapper: wrapper(testQueryClient()), initialProps: { source: capacity, step: "all" } },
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
