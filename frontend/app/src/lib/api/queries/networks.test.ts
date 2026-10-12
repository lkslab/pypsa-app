/**
 * The project networks listing: polling while an entry converts, and the cached
 * reads of an entry dropping when its `version` moves. And the upload's success
 * toast, which carries the rename note.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { NETWORK_ENTRY, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { useTabStore } from "@/stores/tabs"
import { keys } from "./keys"
import { useDeleteNetwork, useProjectNetworks, useUploadNetwork } from "./networks"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
vi.mock("../tasks", () => ({ runTask: vi.fn() }))
const { toast } = await import("sonner")
const { runTask } = await import("../tasks")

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

  it("closes the deleted network's tab in its own project only", async () => {
    const http = stubFetch()
    http.route(LIST, { message: "Network deleted" }, 200)
    const entry = { key: "network:networks/up.record", desc: { kind: "network", path: "networks/up.record" }, state: {} }
    const slice = () => ({ groups: [{ id: "g", entries: [entry], activeKey: entry.key }], focusedGroupId: "g" })
    useTabStore.setState({ activeProjectId: "p1", projects: { p1: slice(), p2: slice() } } as never)
    const { result } = renderHook(() => useDeleteNetwork(), { wrapper: wrapper(testQueryClient()) })
    await act(() => result.current.mutateAsync({ projectId: "p1", path: "networks/up.record" }))
    const { projects } = useTabStore.getState()
    expect(projects.p1.groups.flatMap((g) => g.entries)).toHaveLength(0)
    expect(projects.p2.groups.flatMap((g) => g.entries)).toHaveLength(1)
  })
})

const NOTE = "1 clashing name was suffixed with its component type: Load 1."

describe("upload listing refresh", () => {
  it("invalidates the listing once the task is queued, before it finishes", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks/upload-url", () => ({ task_id: "t1" }))
    const client = testQueryClient()
    client.setQueryData(keys.projectNetworks("p1"), { data: [] })
    let invalidatedMidTask: boolean | undefined
    vi.mocked(runTask).mockImplementationOnce(async (queue) => {
      await queue()
      invalidatedMidTask = client.getQueryState(keys.projectNetworks("p1"))?.isInvalidated
      return { data: { path: "networks/net.record" } }
    })
    const { result } = renderHook(() => useUploadNetwork(), { wrapper: wrapper(client) })
    await act(() => result.current.mutateAsync({ url: "https://host/net.nc", projectId: "p1" }))
    expect(invalidatedMidTask).toBe(true)
  })
})

describe("upload toast", () => {
  beforeEach(() => {
    vi.mocked(toast.success).mockClear()
  })

  const uploaded = async (data: { path?: string; rename_note?: string | null }) => {
    vi.mocked(runTask).mockResolvedValueOnce({ data })
    const { result } = renderHook(() => useUploadNetwork(), { wrapper: wrapper(testQueryClient()) })
    await act(() => result.current.mutateAsync({ url: "https://host/net.nc", projectId: "p1" }))
    return vi.mocked(toast.success).mock.calls[0]
  }

  it("carries the rename note and offers to open the record", async () => {
    const [title, options] = await uploaded({ path: "networks/net.record", rename_note: NOTE })
    expect(title).toBe("Network added")
    expect(options).toMatchObject({ description: NOTE, action: { label: "Open network" } })
  })

  it("a clean upload's toast carries no description", async () => {
    const [, options] = await uploaded({ path: "networks/net.record", rename_note: null })
    expect(options?.description).toBeUndefined()
  })
})
