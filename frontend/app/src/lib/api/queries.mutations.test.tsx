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
  openProjectReport,
  postSeen,
  resetSeen,
  showApiError,
  useAdminDeleteSession,
  useDeleteBoardEntry,
  useSendToReport,
  useAdminSessions,
  useCancelRun,
  useDeleteNetwork,
  useDeleteProject,
  useDeleteRun,
  useDisableUser,
  useEnableUser,
  useSetUserRole,
  useUploadNetwork,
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

describe("useDeleteNetwork", () => {
  it("DELETEs the record by path inside its project", async () => {
    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ projectId: "p1", path: "networks/n1.record" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.method).toBe("DELETE")
    expect(http.last()?.path).toBe("/api/v1/projects/p1/networks")
    expect(http.last()?.url).toContain("path=networks%2Fn1.record")
  })

  it("refreshes the project's listing", async () => {
    const { result, invalidated } = setup(() => useDeleteNetwork())
    result.current.mutate({ projectId: "p1", path: "n1" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["project-networks","p1"]`])
  })

  it("closes the deleted network's tab — the cross-store contract", async () => {
    useTabStore.getState().setActiveProject("p1")
    useTabStore.getState().open({ kind: "network", path: "n1" })
    expect(groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key.includes("n1")))).toBe(
      true,
    )

    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ projectId: "p1", path: "n1" })

    await waitFor(() =>
      expect(
        groupsOf(useTabStore.getState()).some((g) => g.entries.some((e) => e.key.includes("n1"))),
      ).toBe(false),
    )
  })

  it("leaves other tabs alone", async () => {
    useTabStore.getState().setActiveProject("p1")
    useTabStore.getState().open({ kind: "network", path: "n1" })
    useTabStore.getState().open({ kind: "network", path: "n2" })

    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ projectId: "p1", path: "n1" })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const open = groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
    expect(open.some((k) => k.includes("n2"))).toBe(true)
    expect(open.some((k) => k.includes("n1"))).toBe(false)
  })
})

describe("useDeleteProject", () => {
  const contents = {
    runs: [],
    reports: [{ id: "r1", name: "Summary" }],
    sessions: [],
  }

  it("closes the tabs of everything the project held, and forgets its workspace", async () => {
    useTabStore.getState().open({ kind: "network", path: "n1" })
    useTabStore.getState().open({ kind: "report", reportId: "r1" })
    useTabStore.getState().setActiveProject("p2")
    useTabStore.getState().open({ kind: "network", path: "n1" })
    // Deletes are fired from the project list, outside any workspace.
    useTabStore.getState().setActiveProject(null)

    const client = testQueryClient()
    client.setQueryData(["project", "p1", "contents"], contents)
    const { result } = renderHook(() => useDeleteProject(), { wrapper: wrapper(client) })
    result.current.mutate("p1")

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(useTabStore.getState().projects.p1).toBeUndefined()
    // The same path open in another project is a different network, so it stays.
    expect(useTabStore.getState().projects.p2!.groups.flatMap((g) => g.entries.map((e) => e.key))).toEqual([
      "network:n1",
    ])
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

describe("useUploadNetwork", () => {
  beforeEach(() => {
    taskRunner.mockReset()
    vi.mocked(toast.success).mockClear()
  })

  it("offers the new network instead of opening it, so a late upload cannot steal focus", async () => {
    taskRunner.mockResolvedValue({ data: { path: "networks/grid.record" } })
    const { result, invalidated } = setupWithLocation(() => useUploadNetwork())
    result.current.hook.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["project-networks","p9"]`])

    const [message, options] = vi.mocked(toast.success).mock.calls[0] as [
      string,
      { action: { label: string; onClick: () => void } },
    ]
    expect(message).toBe("Network added")
    expect(options.action.label).toBe("Open network")
    expect(result.current.location.pathname).toBe("/")

    options.action.onClick()
    await waitFor(() =>
      expect(result.current.location.pathname).toBe("/projects/p9/networks/networks/grid.record"),
    )
  })

  it("still reports the outcome after the dialog that started it is gone", async () => {
    // The whole non-blocking design rests on this: hook-level callbacks outlive
    // the observer, so closing the dialog mid-upload cannot swallow the result.
    let release: (r: unknown) => void = () => {}
    taskRunner.mockReturnValue(new Promise((r) => (release = r)))

    const client = testQueryClient()
    const { result, unmount } = renderHook(() => useUploadNetwork(), { wrapper: wrapper(client) })
    result.current.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })
    unmount()
    release({ data: { path: "networks/grid.record" } })
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Network added", expect.anything()))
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
    const { result, invalidated } = setup(() => useDeleteNetwork())
    result.current.mutate({ projectId: "p1", path: "n1" })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(ApiError)
    expect((result.current.error as ApiError).message).toBe("Network is locked")
    expect(invalidated).toEqual([])
  })

  it("does not close a tab when the delete failed", async () => {
    useTabStore.getState().open({ kind: "network", path: "n1" })
    http.reply({ detail: "nope" }, 500)

    const { result } = setup(() => useDeleteNetwork())
    result.current.mutate({ projectId: "p1", path: "n1" })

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

const PATH = "results/networks/base.record"
const openTabKeys = () => groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))

describe("useSendToReport", () => {
  it("POSTs the entry, refreshes the board, the report and the project, and toasts with an Open action", async () => {
    http.reply({ report_id: "r1", sent_to_report_at: "2026-10-23T10:00:00Z" })
    const { result, invalidated } = setup(() => useSendToReport("p1", { kind: "network", id: PATH }))
    result.current.mutate("e1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.method).toBe("POST")
    expect(http.last()?.path).toBe("/api/v1/projects/p1/boards/e1/report")
    expect(keys(invalidated)).toEqual(
      expect.arrayContaining([
        `["boards","p1","board","network","${PATH}"]`,
        `["report","r1"]`,
        `["reports"]`,
        `["project","p1","report"]`,
        `["project","p1","contents"]`,
        `["project","p1"]`,
      ]),
    )
    expect(toast.success).toHaveBeenCalledWith("Sent to project report", expect.objectContaining({ action: expect.anything() }))
    const action = vi.mocked(toast.success).mock.calls.at(-1)?.[1]?.action as { label: string; onClick: () => void }
    expect(action.label).toBe("Open")
    action.onClick()
    expect(openTabKeys()).toEqual(["report:r1"])
  })
})

describe("useDeleteBoardEntry", () => {
  it("DELETEs the entry and refreshes only its board", async () => {
    const { result, invalidated } = setup(() => useDeleteBoardEntry("p1", { kind: "network", id: PATH }))
    result.current.mutate("e1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.last()?.method).toBe("DELETE")
    expect(http.last()?.path).toBe("/api/v1/projects/p1/boards/e1")
    expect(keys(invalidated)).toEqual([`["boards","p1","board","network","${PATH}"]`])
  })
})

describe("postSeen", () => {
  beforeEach(() => resetSeen())

  it("POSTs the kind once per entry and kind for the page's life", async () => {
    postSeen("p1", "e1", "viewed")
    postSeen("p1", "e1", "viewed")
    postSeen("p1", "e1", "sent")
    await waitFor(() => expect(http.requests.filter((r) => r.path.endsWith("/seen")).length).toBe(2))
    expect(http.requests.map((r) => r.body)).toEqual([{ kind: "viewed" }, { kind: "sent" }])
    expect(http.last()?.path).toBe("/api/v1/projects/p1/boards/e1/seen")
  })

  it("swallows a failure", async () => {
    http.reply({ detail: "no" }, 500)
    postSeen("p1", "e2", "viewed")
    await waitFor(() => expect(http.requests.length).toBe(1))
    expect(toast.error).not.toHaveBeenCalledWith("no")
  })
})

describe("openProjectReport", () => {
  it("fetches the report, caches it under its own key, and opens its tab", async () => {
    http.reply({
      id: "r7",
      name: "Project report",
      markdown: "",
      project_id: "p1",
      effective_role: "owner",
      created_at: "2026-10-23T10:00:00Z",
      updated_at: "2026-10-23T10:00:00Z",
    })
    const report = await openProjectReport("p1")
    expect(report.id).toBe("r7")
    expect(http.last()?.path).toBe("/api/v1/projects/p1/report")
    expect(openTabKeys()).toEqual(["report:r7"])
  })
})
