/**
 * The mutation hooks are where this module's real behaviour is: which endpoint a
 * write lands on, which cache keys it invalidates, and which cross-store effect
 * it triggers. None of that is visible to tsc, so it is checked here.
 */
import { renderHook, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  recordInvalidations,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { ApiError } from "./client"
import { keys as keys_ } from "./queries/keys"
import {
  showApiError,
  useAdminDeleteSession,
  useAdminSessions,
  useCancelRun,
  useDeleteNetwork,
  useDeleteReport,
  useDeleteRun,
  useProject,
  useDisableUser,
  useEnableUser,
  useSetUserRole,
  useUploadNetwork,
} from "./queries"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
const { toast } = await import("sonner")

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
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

  it("resets the artifact's detail query so an active read refetches", async () => {
    const { result, client } = setup(() => useDeleteNetwork())
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", path: "n1" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(reset).toHaveBeenCalledWith({ queryKey: keys_.networkData("p1", "n1") })
  })
})

describe("useDeleteReport", () => {
  it("resets the report's detail query so an active read refetches", async () => {
    const { result, client } = setup(() => useDeleteReport())
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate("rep1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(reset).toHaveBeenCalledWith({ queryKey: keys_.report("rep1") })
  })
})

describe("useProject", () => {
  it("does not retry a 404", async () => {
    const { client } = setup(() => useProject("p1"))
    await waitFor(() => expect(client.getQueryCache().find({ queryKey: keys_.project("p1") })).toBeDefined())
    const retry = client.getQueryCache().find({ queryKey: keys_.project("p1") })!.options.retry as (
      count: number,
      error: unknown,
    ) => boolean
    expect(retry(0, new ApiError(404, "gone"))).toBe(false)
    expect(retry(0, new ApiError(500, "boom"))).toBe(true)
    expect(retry(1, new ApiError(500, "boom"))).toBe(false)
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
  const UPLOADED = { path: "networks/grid.nc", state: "converting", name: "grid", origin: "upload" }

  beforeEach(() => {
    vi.mocked(toast.success).mockClear()
    http.route("/api/v1/projects/p9/networks/upload-url", UPLOADED, 202)
  })

  it("reports the upload as received and does not navigate", async () => {
    const { result, invalidated } = setupWithLocation(() => useUploadNetwork())
    result.current.hook.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["project-networks","p9"]`])
    expect(toast.success).toHaveBeenCalledWith("Upload received", {
      description: "grid is converting; it appears in the sidebar when ready.",
    })
    expect(result.current.location.pathname).toBe("/")
  })

  it("still reports the outcome after the dialog that started it is gone", async () => {
    // The whole non-blocking design rests on this: hook-level callbacks outlive
    // the observer, so closing the dialog mid-upload cannot swallow the result.
    const client = testQueryClient()
    const { result, unmount } = renderHook(() => useUploadNetwork(), { wrapper: wrapper(client) })
    result.current.mutate({ url: "https://example.org/grid.nc", projectId: "p9" })
    unmount()
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Upload received", expect.anything()))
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

  it("does not reset on failure", async () => {
    http.reply({ detail: "nope" }, 500)
    const { result, client } = setup(() => useDeleteNetwork())
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", path: "n1" })
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(reset).not.toHaveBeenCalled()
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
