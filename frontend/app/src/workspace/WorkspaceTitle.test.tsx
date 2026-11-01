/**
 * The workspace's contribution to the tab title: the focused group's active tab,
 * named the way the tab strip names it, over the project as the baseline.
 */
import { act, render, waitFor } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { RUN, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useTabStore } from "./store"
import type { TabEntry } from "./types"
import { WorkspaceTitle } from "./WorkspaceTitle"

let fetchStub: FetchStub

const entry = (key: string, desc: TabEntry["desc"]): TabEntry => ({ key, desc, state: { fields: {}, scratch: {} } })

const NETWORK_TAB = entry("network:n1", { kind: "network", path: "n1", projectId: "A" })
const REPORT_TAB = entry("report:r1", { kind: "report", reportId: "r1", projectId: "A" })
const RUN_TAB = entry("run:run1", { kind: "run", runId: "run1", projectId: "A" })

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unconfigured",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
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
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })
  fetchStub.route("/api/v1/projects/A/networks", {
    data: [{ path: "n1", name: "Grid", state: "ready", origin: "workflow", version: "v1" }],
  })
  fetchStub.route("/api/v1/reports/r1", {
    id: "r1",
    name: "Q1 review",
    markdown: "",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    project_id: "A",
    effective_role: "editor",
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

  it("titles a focused run tab by its config basename over the project", async () => {
    fetchStub.route("/api/v1/runs/run1", { ...RUN, id: "run1", configfile: "config/test/config.validator.yaml" })
    seedTabs([RUN_TAB], "run:run1")
    renderTitle()
    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Alpha · PyPSA App"))
  })
})
