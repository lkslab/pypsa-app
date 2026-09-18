/**
 * The workspace's contribution to the tab title: the focused group's active tab,
 * named the way the tab strip names it, over the project as the baseline.
 */
import { act, render, waitFor } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { RUN, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { AuthContext, type AuthState } from "@/stores/auth"
import { WorkspaceTitle } from "./WorkspaceTitle"

let fetchStub: FetchStub

const entry = (key: string, desc: TabEntry["desc"]): TabEntry => ({ key, desc, state: {} })

const NETWORK_TAB = entry("network:n1", { kind: "network", networkId: "n1" })
const REPORT_TAB = entry("report:r1", { kind: "report", reportId: "r1" })
const RUN_TAB = entry("run:j1", { kind: "run", runId: "j1" })

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unavailable",
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
}

const seedTabs = (entries: TabEntry[], activeKey: string | null) => {
  useTabStore.setState({
    projects: { A: { groups: [{ id: "g1", entries, activeKey }], focusedGroupId: "g1" } },
    activeProjectId: "A",
  })
}

beforeEach(() => {
  document.title = "PyPSA App"
  fetchStub = stubFetch()
  fetchStub.route("/api/v1/projects/A", {
    id: "A",
    name: "Alpha",
    effective_role: "owner",
    instance_visible: false,
    is_personal: false,
    via_admin: false,
    path_missing: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })
  fetchStub.route("/api/v1/networks/n1", {
    id: "n1",
    name: "Grid",
    filename: "grid.nc",
    created_at: "2026-01-01T00:00:00Z",
    project_id: "A",
    effective_role: "editor",
    record_missing: false,
    owner: { id: "u1", username: "alice" },
  })
  fetchStub.route("/api/v1/reports/r1", {
    id: "r1",
    name: "Q1 review",
    content: {},
    network_ids: [],
    owner: { id: "u1", username: "alice" },
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    project_id: "A",
    effective_role: "editor",
  })
  fetchStub.route("/api/v1/runs/j1", {
    ...RUN,
    id: "j1",
    project_id: "A",
    configfile: "config/test/config.validator.yaml",
  })
  seedTabs([], null)
})

const renderTitle = (runsEnabled = true) =>
  render(
    <AuthContext.Provider value={{ ...AUTH, runsEnabled }}>
      <MemoryRouter initialEntries={["/projects/A"]}>
        <QueryClientProvider client={testQueryClient()}>
          <Routes>
            <Route path="/projects/:projectId" element={<WorkspaceTitle />} />
          </Routes>
        </QueryClientProvider>
      </MemoryRouter>
    </AuthContext.Provider>,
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

  it("names the changes tab, which has no artifact to load", async () => {
    seedTabs([entry("changes", { kind: "changes" })], "changes")
    renderTitle()
    await waitFor(() => expect(document.title).toBe("Changes · Alpha · PyPSA App"))
  })

  it("names the run tab from its config file", async () => {
    seedTabs([RUN_TAB], "run:j1")
    renderTitle(true)
    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Alpha · PyPSA App"))
  })

  it("never fetches the run, and names the project alone, when runs are disabled", async () => {
    seedTabs([RUN_TAB], "run:j1")
    renderTitle(false)
    await waitFor(() => expect(document.title).toBe("Alpha · PyPSA App"))
    expect(fetchStub.requests.some((r) => r.path === "/api/v1/runs/j1")).toBe(false)
  })
})
