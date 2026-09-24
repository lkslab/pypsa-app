/**
 * The mutation hooks are where this module's real behaviour is: which endpoint a
 * write lands on, which cache keys it invalidates, and which cross-store effect
 * it triggers. None of that is visible to tsc, so it is checked here.
 */
import { renderHook, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { groupsOf, useTabStore } from "@/stores/tabs"
import {
  recordInvalidations,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { ApiError } from "./client"
import {
  showApiError,
  useAdminDeleteSession,
  useAdminSessions,
  useCancelRun,
  useDeleteNetwork,
  useDeleteProject,
  useDeleteRun,
  useDisableUser,
  useEnableUser,
  useImportNetwork,
  useRegisterNetworks,
  useSetUserRole,
  useUpdateNetwork,
} from "./queries"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

// The import mutation's subject is what it does once the task settles, not the
// polling itself, so the task runner is stubbed out.
vi.mock("./tasks", () => ({ runTask: vi.fn() }))
const { runTask } = await import("./tasks")
const taskRunner = vi.mocked(runTask)

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
})

/** Render a mutation hook against a fresh client, exposing the invalidations it caused. */
function setup<T>(hook: () => T) {
  const client = testQueryClient()
  const invalidated = recordInvalidations(client)
  const { result } = renderHook(hook, { wrapper: wrapper(client) })
  return { result, invalidated, client }
}

/** Like setup, but also watches where the hook navigated to. */
function setupWithLocation<T>(hook: () => T) {
  const client = testQueryClient()
  const invalidated = recordInvalidations(client)
  const { result } = renderHook(() => ({ hook: hook(), location: useLocation() }), {
    wrapper: wrapper(client),
  })
  return { result, invalidated, client }
}

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("useUpdateNetwork", () => {
  it("PATCHes the network and refreshes both the item and the list", async () => {
    const { result, invalidated } = setup(() => useUpdateNetwork())
    result.current.mutate({ id: "n1", name: "Renamed" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "PATCH",
      path: "/api/v1/networks/n1",
      body: { name: "Renamed" },
    })
    // Both lists show the same network, so a rename has to reach the admin one too.
    expect(keys(invalidated)).toEqual([`["network","n1"]`, `["networks"]`, `["admin","networks"]`])
  })
})

describe("useDeleteNetwork", () => {
  it("uses the owner endpoint by default", async () => {
    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ id: "n1" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.path).toBe("/api/v1/networks/n1")
  })

  it("uses the admin endpoint when the request says so", async () => {
    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ id: "n1", admin: true })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.path).toBe("/api/v1/admin/networks/n1")
  })

  it("refreshes both the owner and the admin list, whichever endpoint was used", async () => {
    const { result, invalidated } = setup(() => useDeleteNetwork())
    result.current.mutate({ id: "n1" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["networks"]`, `["admin","networks"]`])
  })

  it("closes the deleted network's tab — the cross-store contract", async () => {
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
    expect(groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key.includes("n1")))).toBe(
      true,
    )

    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ id: "n1" })

    await waitFor(() =>
      expect(
        groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key.includes("n1"))),
      ).toBe(false),
    )
  })

  it("leaves other tabs alone", async () => {
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
    useTabStore.getState().open({ kind: "network", networkId: "n2" })

    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ id: "n1" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const open = groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
    expect(open.some((k) => k.includes("n2"))).toBe(true)
    expect(open.some((k) => k.includes("n1"))).toBe(false)
  })
})

describe("useDeleteProject", () => {
  const contents = {
    networks: [{ id: "n1", name: "Base case" }],
    runs: [],
    reports: [{ id: "r1", name: "Summary" }],
    sessions: [],
  }

  it("closes the tabs of everything the project held, and forgets its workspace", async () => {
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
    useTabStore.getState().open({ kind: "report", reportId: "r1" })
    useTabStore.getState().setActiveProject("p2")
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
    // Deletes are fired from the project list, outside any workspace.
    useTabStore.getState().setActiveProject(null)

    const client = testQueryClient()
    client.setQueryData(["project", "p1", "contents"], contents)
    const { result } = renderHook(() => useDeleteProject(), { wrapper: wrapper(client) })
    result.current.mutate("p1")

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(useTabStore.getState().projects.p1).toBeUndefined()
    // The same network open elsewhere goes too, the delete took the row with it.
    await waitFor(() =>
      expect(useTabStore.getState().projects.p2!.groups.flatMap((g) => g.entries)).toHaveLength(0),
    )
  })
})

describe("useDeleteRun", () => {
  it("mirrors the network delete, admin branch included", async () => {
    const { result, invalidated } = setup(() => useDeleteRun())
    result.current.mutate({ id: "r1", admin: true })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.path).toBe("/api/v1/admin/runs/r1")
    expect(keys(invalidated)).toEqual([`["runs"]`, `["admin","runs"]`])
  })

  it("closes the deleted run's tab — the cross-store contract", async () => {
    useTabStore.getState().open({ kind: "run", runId: "r1" })
    expect(groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key.includes("r1")))).toBe(
      true,
    )

    const { result } = setup(() => useDeleteRun())
    result.current.mutate({ id: "r1" })

    await waitFor(() =>
      expect(
        groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key.includes("r1"))),
      ).toBe(false),
    )
  })
})

describe("useCancelRun", () => {
  it("POSTs the cancel and refreshes the list and the run", async () => {
    const { result, invalidated } = setup(() => useCancelRun())
    result.current.mutate("r1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "POST", path: "/api/v1/runs/r1/cancel" })
    // A cancelled run changes status in the admin list as much as in the owner's.
    expect(keys(invalidated)).toEqual([`["runs"]`, `["admin","runs"]`, `["run","r1"]`])
  })
})

describe("useImportNetwork", () => {
  beforeEach(() => {
    taskRunner.mockReset()
    vi.mocked(toast.success).mockClear()
  })

  it("opens the new network on its map when it lands in the workspace on screen", async () => {
    taskRunner.mockResolvedValue({ data: { network_id: "n9" } })
    const { result, invalidated } = setupWithLocation(() => useImportNetwork())
    result.current.hook.mutate({ url: "https://example.org/grid.nc", projectId: "p1" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["networks"]`, `["admin","networks"]`])
    const groups = groupsOf(useTabStore.getState())
    expect(groups.flatMap((g) => g.entries.map((e) => e.key))).toEqual(["network:n9"])
    expect(groups[0]?.activeKey).toBe("network:n9")
    // A fresh tab carries no view, so the lens toggle's default, the map, shows.
    expect(groups[0]?.entries[0]?.state).toEqual({})
    expect(toast.success).toHaveBeenCalledWith("Network imported")
    // Nothing fetched: the project came with the request.
    expect(http.requests.some((r) => r.path === "/api/v1/networks/n9")).toBe(false)
  })

  it("only offers the network when it lands in another project, so a late import cannot steal focus", async () => {
    taskRunner.mockResolvedValue({ data: { network_id: "n9" } })
    const { result } = setupWithLocation(() => useImportNetwork())
    result.current.hook.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(groupsOf(useTabStore.getState()).every((g) => g.entries.length === 0)).toBe(true)
    const [, options] = vi.mocked(toast.success).mock.calls[0] as [
      string,
      { action: { label: string; onClick: () => void } },
    ]
    expect(options.action.label).toBe("Open network")
  })

  it("offers the new network instead of opening it when no project was named", async () => {
    taskRunner.mockResolvedValue({ data: { network_id: "n9" } })
    http.route("/api/v1/networks/n9", {
      id: "n9",
      name: "",
      filename: "n9.nc",
      created_at: "2026-01-01T00:00:00Z",
      project_id: "p9",
      effective_role: "editor",
      record_missing: false,
    })
    const { result, invalidated } = setupWithLocation(() => useImportNetwork())
    result.current.hook.mutate({ url: "https://example.org/grid.nc" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["networks"]`, `["admin","networks"]`])

    const [message, options] = vi.mocked(toast.success).mock.calls[0] as [
      string,
      { action: { label: string; onClick: () => void } },
    ]
    expect(message).toBe("Network imported")
    expect(options.action.label).toBe("Open network")
    expect(result.current.location.pathname).toBe("/")

    // Resolved on click, through the same query useNetwork uses, not eagerly on import.
    expect(http.requests.some((r) => r.path === "/api/v1/networks/n9")).toBe(false)
    options.action.onClick()
    await waitFor(() => expect(result.current.location.pathname).toBe("/projects/p9/networks/n9"))
  })

  it("still reports the outcome after the dialog that started it is gone", async () => {
    // The whole non-blocking design rests on this: hook-level callbacks outlive
    // the observer, so closing the dialog mid-import cannot swallow the result.
    let release: (r: unknown) => void = () => {}
    taskRunner.mockReturnValue(new Promise((r) => (release = r)))

    const client = testQueryClient()
    const { result, unmount } = renderHook(() => useImportNetwork(), { wrapper: wrapper(client) })
    result.current.mutate({ url: "https://example.org/grid.nc" })
    unmount()

    release({ data: { network_id: "n9" } })
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Network imported", expect.anything()))
  })
})

describe("useRegisterNetworks", () => {
  const landed = (id: string) => ({
    id,
    name: id,
    filename: `${id}.nc`,
    created_at: "2026-01-01T00:00:00Z",
    project_id: "p1",
    effective_role: "editor",
    record_missing: false,
  })

  beforeEach(() => {
    vi.mocked(toast.success).mockClear()
  })

  it("registers the files in order and opens a tab for each, the last one showing", async () => {
    http.reply(landed("n1"))
    http.reply(landed("n2"))
    const { result, invalidated } = setup(() => useRegisterNetworks())
    result.current.mutate({
      files: [
        { path: "/data/a.nc", name: "n1" },
        { path: "/data/b.nc", name: "n2" },
      ],
      projectId: "p1",
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.requests.map((r) => r.body)).toEqual([
      { path: "/data/a.nc", project_id: "p1", name: "n1" },
      { path: "/data/b.nc", project_id: "p1", name: "n2" },
    ])
    // One invalidation per landed file, so the sidebar fills in as they convert.
    expect(keys(invalidated).filter((k) => k === `["networks"]`)).toHaveLength(2)
    const groups = groupsOf(useTabStore.getState())
    expect(groups.flatMap((g) => g.entries.map((e) => e.key))).toEqual(["network:n1", "network:n2"])
    expect(groups[0]?.activeKey).toBe("network:n2")
    expect(toast.success).toHaveBeenCalledWith("2 networks imported")
  })

  it("keeps a failed file out of the tabs and reports it in its outcome", async () => {
    http.reply({ detail: "not a network file" }, 422)
    http.reply(landed("n2"))
    const { result } = setup(() => useRegisterNetworks())
    const seen: string[] = []
    result.current.mutate({
      files: [
        { path: "/data/a.txt", name: "n1" },
        { path: "/data/b.nc", name: "n2" },
      ],
      projectId: "p1",
      onProgress: (o) => seen.push(`${o.name}:${o.ok}`),
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(seen).toEqual(["n1:false", "n2:true"])
    expect(result.current.data?.[0]).toMatchObject({ ok: false, error: "not a network file" })
    const groups = groupsOf(useTabStore.getState())
    expect(groups.flatMap((g) => g.entries.map((e) => e.key))).toEqual(["network:n2"])
    expect(toast.error).toHaveBeenCalledWith("1 of 2 networks failed to import")
  })
})

describe("useSetUserRole", () => {
  it("PATCHes the role endpoint and refreshes the user list", async () => {
    const { result, invalidated } = setup(() => useSetUserRole())
    result.current.mutate({ userId: "u1", role: "admin" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({
      method: "PATCH",
      path: "/api/v1/admin/users/u1/role",
      body: { role: "admin" },
    })
    expect(keys(invalidated)).toEqual([`["admin","users"]`])
  })
})

describe("useDisableUser", () => {
  it("POSTs the disable endpoint and refreshes the user list", async () => {
    const { result, invalidated } = setup(() => useDisableUser())
    result.current.mutate("u1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "POST", path: "/api/v1/admin/users/u1/disable" })
    expect(keys(invalidated)).toEqual([`["admin","users"]`])
  })
})

describe("useEnableUser", () => {
  it("POSTs the enable endpoint and refreshes the user list", async () => {
    const { result, invalidated } = setup(() => useEnableUser())
    result.current.mutate("u1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "POST", path: "/api/v1/admin/users/u1/enable" })
    expect(keys(invalidated)).toEqual([`["admin","users"]`])
  })
})

describe("useAdminSessions", () => {
  it("GETs the sessions list with the given params", async () => {
    http.route("/api/v1/admin/sessions", {
      data: [],
      meta: { count: 0, limit: 50, offset: 0, total: 0 },
    })
    const { result } = setup(() => useAdminSessions({ offset: 0, limit: 50, sort_by: "updated_at" }))
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "GET", path: "/api/v1/admin/sessions" })
  })
})

describe("useAdminDeleteSession", () => {
  it("DELETEs the session and refreshes the sessions list", async () => {
    const { result, invalidated } = setup(() => useAdminDeleteSession())
    result.current.mutate("s1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()).toMatchObject({ method: "DELETE", path: "/api/v1/admin/sessions/s1" })
    expect(keys(invalidated)).toEqual([`["admin","sessions"]`])
  })
})

describe("failed writes", () => {
  it("surfaces the server's detail as an ApiError and does not invalidate", async () => {
    http.reply({ detail: "Network is locked" }, 409)
    const { result, invalidated } = setup(() => useUpdateNetwork())
    result.current.mutate({ id: "n1", name: "x" })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(ApiError)
    expect((result.current.error as ApiError).message).toBe("Network is locked")
    expect(invalidated).toEqual([])
  })

  it("does not close a tab when the delete failed", async () => {
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
    http.reply({ detail: "nope" }, 500)

    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ id: "n1" })

    await waitFor(() => expect(result.current.isError).toBe(true))
    const open = groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
    expect(open.some((k) => k.includes("n1"))).toBe(true)
  })
})

describe("showApiError", () => {
  beforeEach(() => {
    // The failed-write cases above route through showApiError too.
    vi.mocked(toast.error).mockClear()
  })

  it("surfaces a refused write as an error toast", () => {
    showApiError(new ApiError(403, "You do not have permission to do that."))
    expect(toast.error).toHaveBeenCalledWith("You do not have permission to do that.")
  })

  it("shows the message of any other failure", () => {
    showApiError(new ApiError(500, "Boom"))
    expect(toast.error).toHaveBeenCalledWith("Boom")
  })

  it("stringifies a thrown non-Error", () => {
    showApiError("plain string")
    expect(toast.error).toHaveBeenCalledWith("plain string")
  })
})
