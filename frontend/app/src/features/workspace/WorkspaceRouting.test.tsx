/**
 * URL <-> tab store routing through the real UrlSync bridge. A run URL becomes
 * a run tab like any other artifact, and an unresolvable route keeps its URL
 * and shows "not found".
 */
import { act, render, screen, waitFor, within } from "@testing-library/react"
import { createMemoryRouter, RouterProvider } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { EditorArea } from "@/components/shell/EditorArea"
import type { RunSummary } from "@/lib/api/client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useTabStore } from "@/stores/tabs"
import { EMPTY_CONTENTS, RUN as RUN_DETAIL, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ProjectUrlSync } from "./WorkspaceShell"
// Warm the run tab's lazy chunk, whose on-demand transform would blow the findBy budget.
import "@/features/runs/RunPage"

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
  execEnabled: false,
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

/**
 * The editor's own open-tabs strip, scoped by its `data-tabstrip` marker. A
 * network tab's SectionBar (its Map/Tables switch) is a second "tab"-rooted
 * widget once it mounts, so a bare `findByRole("tab")` turns ambiguous.
 */
const editorTabStrip = () => document.querySelector("[data-tabstrip]") as HTMLElement

describe("workspace page routing", () => {
  it("treats the withdrawn overview route as not found, keeping the URL and no tab", async () => {
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/overview")
    })

    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    expect(router.state.location.pathname).toBe("/projects/A/overview")
  })

  it("opens a run URL as a tab beside an open network tab, and back restores the network", async () => {
    fetchStub.route("/api/v1/runs/r1", { ...RUN_DETAIL, id: "r1", project_id: "A", status: "RUNNING" })
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r1")
    })

    // AUTH disables runs, so the run tab settles on this state rather than
    // the run itself.
    expect(await screen.findByText("Runs unavailable")).toBeInTheDocument()
    expect(screen.getAllByRole("tab")).toHaveLength(2)
    expect(router.state.location.pathname).toBe("/projects/A/runs/r1")

    // The strip tab itself fetches the run independently of the panel, so it
    // still shows the status glyph while the panel reports "unavailable".
    expect(within(editorTabStrip()).getByRole("img", { name: "Running" })).toBeInTheDocument()

    await act(async () => {
      await router.navigate(-1)
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/networks/n1"))
    expect(screen.queryByText("Runs unavailable")).not.toBeInTheDocument()
  })

  it("carries the status reason in the strip tab's status glyph title", async () => {
    fetchStub.route("/api/v1/runs/r1", {
      ...RUN_DETAIL,
      id: "r1",
      project_id: "A",
      status: "FAILED",
      status_reason: "exceeded max duration",
    })
    const router = renderAt("/projects/A")

    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r1")
    })

    expect(
      await within(editorTabStrip()).findByTitle("Failed: exceeded max duration"),
    ).toBeInTheDocument()
  })

  it("shows not found for a run the project does not hold and nobody can read", async () => {
    fetchStub.route("/api/v1/runs/r9", { detail: "Run not found" }, 404)
    const router = renderAt("/projects/A")
    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r9")
    })

    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    expect(screen.getAllByRole("tab")).toHaveLength(1)
    expect(router.state.location.pathname).toBe("/projects/A/runs/r9")
  })

  it("still canonicalizes the bare project route to the focused tab", async () => {
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", networkId: "n1" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/networks/n1"))
  })
})
