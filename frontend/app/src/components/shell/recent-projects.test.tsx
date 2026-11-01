/**
 * useRecentProjects: the switcher's menu and the off-project sidebar body
 * share this resolution. Exercised through the real useProjects query and
 * the layout store (the shared harness's stubFetch/testQueryClient), not a
 * wholesale @/lib/api/queries mock, so RECENTS_CAP truncation is pinned
 * against a real request/response shape rather than a mocked hook.
 */
import { renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useTabStore } from "@/workspace"
import { useSidebarState } from "./sidebar-state"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { useRecentProjects } from "./recent-projects"

let http: FetchStub

const projectSummary = (id: string, name: string) => ({
  id,
  name,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const routeProjects = (ids: string[]) =>
  http.route("/api/v1/projects/", {
    data: ids.map((id) => projectSummary(id, `Project ${id}`)),
    meta: { count: ids.length, limit: 100, offset: 0, total: ids.length },
  })

beforeEach(() => {
  http = stubFetch()
  useSidebarState.setState({ recentProjects: [] })
  useTabStore.setState({ activeProjectId: null })
})

describe("useRecentProjects", () => {
  it("caps the resolved list at five, even with more recents recorded", async () => {
    const ids = ["P1", "P2", "P3", "P4", "P5", "P6", "P7"]
    routeProjects(ids)
    useSidebarState.setState({ recentProjects: ids })

    const { result } = renderHook(() => useRecentProjects(), { wrapper: wrapper(testQueryClient()) })

    await waitFor(() => expect(result.current.isPending).toBe(false))
    expect(result.current.projects.map((p) => p.id)).toEqual(["P1", "P2", "P3", "P4", "P5"])
  })

  it("still pins the URL project first when recents alone already fill the cap", async () => {
    const ids = ["P1", "P2", "P3", "P4", "P5", "P9"]
    routeProjects(ids)
    useSidebarState.setState({ recentProjects: ["P1", "P2", "P3", "P4", "P5"] })
    useTabStore.setState({ activeProjectId: "P9" })

    const { result } = renderHook(() => useRecentProjects(), { wrapper: wrapper(testQueryClient()) })

    await waitFor(() => expect(result.current.isPending).toBe(false))
    // P9 (the URL project, not yet in recents) leads, still capped at five.
    expect(result.current.projects.map((p) => p.id)).toEqual(["P9", "P1", "P2", "P3", "P4"])
  })

  it("drops ids the project lookup no longer returns", async () => {
    routeProjects(["P1"])
    useSidebarState.setState({ recentProjects: ["P1", "Deleted"] })

    const { result } = renderHook(() => useRecentProjects(), { wrapper: wrapper(testQueryClient()) })

    await waitFor(() => expect(result.current.isPending).toBe(false))
    expect(result.current.projects.map((p) => p.id)).toEqual(["P1"])
  })
})
