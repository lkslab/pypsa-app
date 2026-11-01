import { act, renderHook } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import type { ProjectContentsResponse } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { focusedGroup, tabKey, useTabStore } from "@/workspace"
import { memberOf, useOpenInProject } from "./open"

const contents = (over: Partial<ProjectContentsResponse> = {}): ProjectContentsResponse => ({
  reports: [],
  runs: [],
  sessions: [],
  ...over,
})

describe("memberOf", () => {
  it("says true for any network once contents exist, since a path is project-relative by construction", () => {
    expect(memberOf(contents(), { kind: "network", path: "results/networks/base.record" })).toBe(true)
  })

  it("says true for a run the project holds and false otherwise", () => {
    const runs = [{ id: "r1" } as ProjectContentsResponse["runs"][number]]
    expect(memberOf(contents({ runs }), { kind: "run", runId: "r1" })).toBe(true)
    expect(memberOf(contents({ runs }), { kind: "run", runId: "r2" })).toBe(false)
  })

  it("is undefined without contents, for runs", () => {
    expect(memberOf(undefined, { kind: "run", runId: "r1" })).toBeUndefined()
  })
})

function useHarness(projectId: string | undefined) {
  return { open: useOpenInProject(projectId), location: useLocation() }
}

describe("useOpenInProject", () => {
  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("opens a network as a tab keyed by its path and leaves the location alone", () => {
    stubFetch()
    const client = testQueryClient()
    client.setQueryData(keys.projectContents("p1"), contents())
    useTabStore.getState().setActiveProject("p1")
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "network", path: "results/networks/base.record" }))

    const key = tabKey({ kind: "network", path: "results/networks/base.record" })
    expect(key).toBe("network:results/networks/base.record")
    expect(focusedGroup(useTabStore.getState()).entries.map((e) => e.key)).toContain(key)
    expect(result.current.location.pathname).toBe("/projects/p1")
  })

  it("opens a network tab even before the project contents have loaded", () => {
    stubFetch()
    useTabStore.getState().setActiveProject("p1")
    const { result } = renderHook(() => useHarness("p1"), {
      wrapper: wrapper(testQueryClient(), ["/projects/p1"]),
    })

    act(() => result.current.open({ kind: "network", path: "networks/up.record" }))

    expect(focusedGroup(useTabStore.getState()).entries.map((e) => e.key)).toContain(
      "network:networks/up.record",
    )
  })

  it("navigates a run of another project to its in-project path", () => {
    stubFetch()
    const client = testQueryClient()
    client.setQueryData(keys.projectContents("p1"), contents())
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "run", runId: "r9" }))

    expect(result.current.location.pathname).toBe("/projects/p1/runs/r9")
  })

  it("navigates a report of another project to its tabHref address", () => {
    stubFetch()
    const client = testQueryClient()
    client.setQueryData(keys.projectContents("p1"), contents())
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "report", reportId: "r1" }))
    expect(result.current.location.pathname).toBe("/projects/p1/reports/r1")
  })

  it("does nothing while pending", () => {
    stubFetch()
    const client = testQueryClient()
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "run", runId: "r9" }))

    expect(result.current.location.pathname).toBe("/projects/p1")
  })
})
