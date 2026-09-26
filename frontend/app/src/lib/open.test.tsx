import { act, renderHook } from "@testing-library/react"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import type { ProjectContentsResponse } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { focusedGroup, tabKey, useTabStore } from "@/stores/tabs"
import { memberOf, projectPath, runPath, runsPath, useOpenInProject } from "./open"

const contents = (over: Partial<ProjectContentsResponse> = {}): ProjectContentsResponse => ({
  networks: [],
  reports: [],
  runs: [],
  sessions: [],
  ...over,
})

describe("memberOf", () => {
  it("says true for a network the project holds", () => {
    expect(
      memberOf(contents({ networks: [{ id: "n1" } as ProjectContentsResponse["networks"][number]] }), {
        kind: "network",
        networkId: "n1",
      }),
    ).toBe(true)
  })

  it("says false for a network the project does not hold", () => {
    expect(memberOf(contents({ networks: [] }), { kind: "network", networkId: "n1" })).toBe(false)
  })

  it("says true for a run the project holds and false otherwise", () => {
    const runs = [{ id: "r1" } as ProjectContentsResponse["runs"][number]]
    expect(memberOf(contents({ runs }), { kind: "run", runId: "r1" })).toBe(true)
    expect(memberOf(contents({ runs }), { kind: "run", runId: "r2" })).toBe(false)
  })

  it("is undefined without contents", () => {
    expect(memberOf(undefined, { kind: "network", networkId: "n1" })).toBeUndefined()
  })
})

describe("projectPath", () => {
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

describe("runsPath", () => {
  it("scopes the runs list to a project", () => {
    expect(runsPath("p1")).toBe("/runs?project=p1")
  })

  it("addresses the unscoped runs list without an id", () => {
    expect(runsPath()).toBe("/runs")
  })
})

function useHarness(projectId: string | undefined) {
  return { open: useOpenInProject(projectId), location: useLocation() }
}

describe("useOpenInProject", () => {
  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("opens a tab for a member and leaves the location alone", () => {
    stubFetch()
    const client = testQueryClient()
    client.setQueryData(
      keys.projectContents("p1"),
      contents({ networks: [{ id: "n1" } as ProjectContentsResponse["networks"][number]] }),
    )
    useTabStore.getState().setActiveProject("p1")
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "network", networkId: "n1" }))

    const key = tabKey({ kind: "network", networkId: "n1" })
    expect(focusedGroup(useTabStore.getState()).entries.map((e) => e.key)).toContain(key)
    expect(result.current.location.pathname).toBe("/projects/p1")
  })

  it("navigates a stranger to its in-project path", () => {
    stubFetch()
    const client = testQueryClient()
    client.setQueryData(keys.projectContents("p1"), contents())
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "network", networkId: "n9" }))

    expect(result.current.location.pathname).toBe("/projects/p1/networks/n9")
  })

  it("does nothing while pending", () => {
    stubFetch()
    const client = testQueryClient()
    const { result } = renderHook(() => useHarness("p1"), { wrapper: wrapper(client, ["/projects/p1"]) })

    act(() => result.current.open({ kind: "network", networkId: "n9" }))

    expect(result.current.location.pathname).toBe("/projects/p1")
  })
})
