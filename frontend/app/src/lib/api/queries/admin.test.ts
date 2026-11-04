/**
 * The admin hooks: which endpoint each write lands on and which cache keys it
 * refreshes. None of that is visible to tsc, so it is checked here.
 */
import { waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { LIST_META, ME, apiRequests, recordInvalidations, renderAppHook, stubFetch } from "@/test/query-harness"
import { useAdminDeleteSession, useAdminSessions, useDisableUser, useEnableUser, useSetUserRole } from "./admin"

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("useSetUserRole", () => {
  it("PATCHes the role endpoint and refreshes the user list", async () => {
    const http = stubFetch()
    http.route("/api/v1/admin/users/u1/role", ME)
    const { result, client } = renderAppHook(() => useSetUserRole(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate({ userId: "u1", role: "admin" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({
      method: "PATCH",
      path: "/api/v1/admin/users/u1/role",
      body: { role: "admin" },
    })
    expect(keys(invalidated)).toEqual([`["admin","users"]`])
  })
})

describe("useDisableUser", () => {
  it("POSTs the disable endpoint and refreshes the user list", async () => {
    const http = stubFetch()
    http.route("/api/v1/admin/users/u1/disable", null, 204)
    const { result, client } = renderAppHook(() => useDisableUser(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate("u1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({ method: "POST", path: "/api/v1/admin/users/u1/disable" })
    expect(keys(invalidated)).toEqual([`["admin","users"]`])
  })
})

describe("useEnableUser", () => {
  it("POSTs the enable endpoint and refreshes the user list", async () => {
    const http = stubFetch()
    http.route("/api/v1/admin/users/u1/enable", null, 204)
    const { result, client } = renderAppHook(() => useEnableUser(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate("u1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({ method: "POST", path: "/api/v1/admin/users/u1/enable" })
    expect(keys(invalidated)).toEqual([`["admin","users"]`])
  })
})

describe("useAdminSessions", () => {
  it("GETs the sessions list with the given params", async () => {
    const http = stubFetch()
    http.route("/api/v1/admin/sessions", { data: [], meta: LIST_META })
    const { result } = renderAppHook(() => useAdminSessions({ offset: 0, limit: 50, sort_by: "updated_at" }), {
      stub: http,
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({ method: "GET", path: "/api/v1/admin/sessions" })
  })
})

describe("useAdminDeleteSession", () => {
  it("DELETEs the session and refreshes the sessions list", async () => {
    const http = stubFetch()
    http.route("/api/v1/admin/sessions/s1", null, 204)
    const { result, client } = renderAppHook(() => useAdminDeleteSession(), { stub: http })
    const invalidated = recordInvalidations(client)
    result.current.mutate("s1")
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(apiRequests(http).at(-1)).toMatchObject({ method: "DELETE", path: "/api/v1/admin/sessions/s1" })
    expect(keys(invalidated)).toEqual([`["admin","sessions"]`])
  })
})
