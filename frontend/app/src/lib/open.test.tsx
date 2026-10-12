import { act, renderHook } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import type { ProjectContentsResponse } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { focusedGroup, tabKey, useTabStore } from "@/stores/tabs"
import { memberOf, projectPath, runPath, useOpenInProject } from "./open"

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

describe("projectPath", () => {
  it("addresses a network by its record path, slashes kept and segments encoded", () => {
    expect(projectPath("p1", { kind: "network", path: "results/networks/base s.record" })).toBe(
      "/projects/p1/networks/results/networks/base%20s.record",
    )
  })

  it("addresses a report inside the project", () => {
    expect(projectPath("p1", { kind: "report", reportId: "r1" })).toBe("/projects/p1/reports/r1")
  })

  it("addresses a run inside the project", () => {
    expect(projectPath("p1", { kind: "run", runId: "r1" })).toBe("/projects/p1/runs/r1")
  })
})

describe("runPath", () => {
  it("addresses a run inside the project", () => {
    expect(runPath("p1", "r1")).toBe("/projects/p1/runs/r1")
  })

  it("carries section and job as query params", () => {
    expect(runPath("p1", "r1", { section: "jobs", job: "3" })).toBe(
      "/projects/p1/runs/r1?section=jobs&job=3",
    )
  })

  it("omits empty opts", () => {
    expect(runPath("p1", "r1", {})).toBe("/projects/p1/runs/r1")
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

  it("does nothing while pending", () => {
    stubFetch()
    const client = testQueryClient()
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "run", runId: "r9" }))

    expect(result.current.location.pathname).toBe("/projects/p1")
  })
})
