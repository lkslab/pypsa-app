/**
 * The workspace's contribution to the tab title: the focused group's active tab,
 * named the way the tab strip names it, over the project as the baseline.
 */
import { act, waitFor } from "@testing-library/react"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import {
  PROJECT,
  RUN,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { useTabStore } from "./store"
import type { TabEntry } from "./types"
import { WorkspaceTitle } from "./WorkspaceTitle"

let fetchStub: FetchStub

const entry = (key: string, desc: TabEntry["desc"]): TabEntry => ({
  key,
  desc,
  state: { fields: {}, scratch: {} },
})

const NETWORK_TAB = entry("network:n1", { kind: "network", path: "n1", projectId: "A" })
const REPORT_TAB = entry("report:r1", { kind: "report", reportId: "r1", projectId: "A" })
const RUN_TAB = entry("run:run1", { kind: "run", runId: "run1", projectId: "A" })

const seedTabs = (entries: TabEntry[], activeKey: string | null) => {
  useTabStore.setState({
    projects: { A: { groups: [{ id: "g1", entries, activeKey }], focusedGroupId: "g1" } },
    activeProjectId: "A",
  })
}

beforeEach(() => {
  document.title = "PyPSA App"
  fetchStub = stubFetch()
  routeProject(fetchStub, { ...PROJECT, id: "A", name: "Alpha", effective_role: "owner" })
  fetchStub.route("/api/v1/projects/A/networks", {
    data: [{ path: "n1", name: "Grid", state: "ready", origin: "workflow", version: "v1" }],
  })
  fetchStub.route("/api/v1/reports/r1", {
    id: "r1",
    name: "Q1 review",
    slug: "report",
    markdown: "",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    project_id: "A",
    effective_role: "editor",
  })
  seedTabs([], null)
})

const renderTitle = (runsEnabled = true) =>
  renderApp(
    <Routes>
      <Route path="/projects/:projectId" element={<WorkspaceTitle />} />
    </Routes>,
    { route: "/projects/A", stub: fetchStub, auth: { version: { runs_enabled: runsEnabled } } },
  )

describe("WorkspaceTitle", () => {
  it("follows the focused group's active tab", async () => {
    seedTabs([NETWORK_TAB, REPORT_TAB], "network:n1")
    renderTitle()

    await waitFor(() => expect(document.title).toBe("Grid · Alpha · PyPSA App"))

    act(() => useTabStore.getState().activate("g1", "report:r1"))
    await waitFor(() => expect(document.title).toBe("Q1 review · Alpha · PyPSA App"))
  })

  it("names the project alone on the empty workspace", async () => {
    renderTitle()
    await waitFor(() => expect(document.title).toBe("Alpha · PyPSA App"))
  })

  it("titles a focused run tab by its config basename over the project", async () => {
    fetchStub.route("/api/v1/runs/run1", {
      ...RUN,
      id: "run1",
      configfile: "config/test/config.validator.yaml",
    })
    seedTabs([RUN_TAB], "run:run1")
    renderTitle()
    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Alpha · PyPSA App"))
  })

  it("keeps the fallback name of a tab whose listing fails", async () => {
    fetchStub.route("/api/v1/projects/A/networks", { detail: "boom" }, 500)
    seedTabs([NETWORK_TAB], "network:n1")
    renderTitle()
    await waitFor(() => expect(document.title).toBe("n1 · Alpha · PyPSA App"))
  })
})
