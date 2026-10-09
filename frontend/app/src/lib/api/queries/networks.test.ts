/**
 * usePendingImports' label: a file's name verbatim, or a URL's last path
 * segment with any query string or fragment stripped first, so a signed
 * URL's token never leaks into the sidebar's pending row. And the success
 * toasts of an import or a register, which carry the network's rename note.
 */
import { act, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { queryClient } from "../query-client"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { NETWORK_IMPORT_KEY, useImportNetwork, usePendingImports, useRegisterNetworks } from "./networks"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
vi.mock("../tasks", () => ({ runTask: vi.fn() }))
const { toast } = await import("sonner")
const { runTask } = await import("../tasks")

function pend(source: { file: File; projectId?: string } | { url: string; projectId?: string }) {
  const mutation = queryClient.getMutationCache().build(queryClient, {
    mutationKey: NETWORK_IMPORT_KEY,
    mutationFn: () => new Promise(() => {}),
  })
  void mutation.execute(source)
}

const renderPending = (projectId: string) =>
  renderHook(() => usePendingImports(projectId), { wrapper: wrapper(queryClient) })

afterEach(() => {
  queryClient.getMutationCache().clear()
})

describe("usePendingImports label", () => {
  it("uses the file name verbatim", () => {
    pend({ file: new File(["x"], "network.nc"), projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("network.nc")
  })

  it("takes a URL's last path segment", () => {
    pend({ url: "https://host/path/to/network.nc", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("network.nc")
  })

  it("strips a query string before taking the last segment, so a token never leaks in", () => {
    pend({ url: "https://host/net.nc?token=secret", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("net.nc")
  })

  it("strips a fragment too", () => {
    pend({ url: "https://host/net.nc#section", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("net.nc")
  })

  it("drops a trailing slash before reading the segment", () => {
    pend({ url: "https://host/path/net.nc/", projectId: "p1" })
    const { result } = renderPending("p1")
    expect(result.current[0]?.label).toBe("net.nc")
  })
})

const NOTE = "1 clashing name was suffixed with its component type: Load 1."

describe("import and register toasts", () => {
  beforeEach(() => {
    vi.mocked(toast.success).mockClear()
  })

  const imported = async (data: { network_id?: string; rename_note?: string | null }) => {
    vi.mocked(runTask).mockResolvedValueOnce({ data })
    const { result } = renderHook(() => useImportNetwork(), { wrapper: wrapper(testQueryClient()) })
    await act(() => result.current.mutateAsync({ url: "https://host/net.nc", projectId: "p1" }))
    return vi.mocked(toast.success).mock.calls[0]
  }

  it("an import's toast carries the rename note", async () => {
    const [title, options] = await imported({ network_id: "n1", rename_note: NOTE })
    expect(title).toBe("Network imported")
    expect(options).toMatchObject({ description: NOTE, action: { label: "Open network" } })
  })

  it("a clean import's toast carries no description", async () => {
    const [, options] = await imported({ network_id: "n1", rename_note: null })
    expect(options?.description).toBeUndefined()
  })

  const registered = async (renameNote: string | null) => {
    const http = stubFetch()
    http.route("/api/v1/networks/register", {
      id: "n1",
      filename: "net.nc",
      created_at: "2026-01-01T00:00:00Z",
      project_id: "p1",
      effective_role: "editor",
      record_missing: false,
      rename_note: renameNote,
    })
    const { result } = renderHook(() => useRegisterNetworks(), { wrapper: wrapper(testQueryClient()) })
    await act(() =>
      result.current.mutateAsync({ files: [{ path: "/data/net.nc", name: "net.nc" }], projectId: "p1" }),
    )
    return vi.mocked(toast.success).mock.calls[0]
  }

  it("a register's toast carries the rename note", async () => {
    expect(await registered(NOTE)).toEqual(["Network imported", { description: NOTE }])
  })

  it("a clean register's toast carries no description", async () => {
    expect(await registered(null)).toEqual(["Network imported", { description: undefined }])
  })
})
