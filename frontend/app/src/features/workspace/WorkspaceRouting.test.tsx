/**
 * URL <-> tab store routing through the real UrlSync bridge. Workspace pages
 * (the overview route) never become tabs, and the URL stays put while one is
 * on screen, exactly like an unresolvable route does today.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import { createMemoryRouter, RouterProvider } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { EditorArea } from "@/components/shell/EditorArea"
import type { RunSummary } from "@/lib/api/client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useTabStore } from "@/stores/tabs"
import { EMPTY_CONTENTS, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ProjectUrlSync } from "./WorkspaceShell"

const RUN: RunSummary = {
  id: "r1",
  status: "RUNNING",
  kind: "study",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile: "config/a.yaml",
  backend: { id: "b1", name: "local", is_active: true },
  created_at: "2026-01-01T00:00:00Z",
  project_id: "A",
  effective_role: "owner",
  has_config_snapshot: false,
  monitored: false,
}

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: false,
  agent: "unavailable",
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  fetchStub.route("/api/v1/projects/A", {
    id: "A",
    name: "Alpha",
    effective_role: "owner",
    instance_visible: false,
    is_personal: false,
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })
  fetchStub.route("/api/v1/projects/A/contents", {
    ...EMPTY_CONTENTS,
    networks: [{ id: "n1", name: "Base case" }],
    runs: [RUN],
  })
  fetchStub.route("/api/v1/projects/A/workflow", {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: null,
    branch: null,
  })
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        path: "/projects/:projectId/*",
        element: (
          <>
            <ProjectUrlSync />
            <EditorArea />
          </>
        ),
      },
    ],
    { initialEntries: [path] },
  )
  render(
    <QueryClientProvider client={testQueryClient()}>
      <AuthContext.Provider value={AUTH}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return router
}

describe("workspace page routing", () => {
  it("shows the overview instead of an open network tab when navigating there, and the URL stays", async () => {
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await screen.findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/overview")
    })

    expect(await screen.findByRole("heading", { name: "Alpha" }, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()
    expect(router.state.location.pathname).toBe("/projects/A/overview")
  })

  it("opens a run from an overview row, navigates to its URL, and back returns to the overview", async () => {
    const router = renderAt("/projects/A/overview")
    await screen.findByRole("heading", { name: "Alpha" }, { timeout: 4000 })

    const row = await screen.findByText("a.yaml")
    await act(async () => {
      row.click()
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/runs/r1"))
    // The run page chunk loads lazily, so the previous overview stays on
    // screen behind the Suspense boundary until it resolves. AUTH disables
    // runs, so the run page settles on this state rather than the run itself.
    expect(await screen.findByText("Runs unavailable")).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Alpha" })).not.toBeInTheDocument()

    await act(async () => {
      await router.navigate(-1)
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/overview"))
    expect(await screen.findByRole("heading", { name: "Alpha" })).toBeInTheDocument()
  })

  it("still canonicalizes the bare project route to the focused tab", async () => {
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await screen.findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/networks/n1"))
  })
})
