/**
 * URL <-> tab store routing through the real UrlSync bridge. A run URL becomes
 * a run tab like any other artifact, and an unresolvable route keeps its URL
 * and shows "not found".
 */
import { act, render, screen, waitFor, within } from "@testing-library/react"
import { createMemoryRouter, RouterProvider } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { EditorArea } from "./EditorArea"
import type { RunSummary } from "@/lib/api/client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useTabStore } from "./store"
import {
  editorTabStrip,
  EMPTY_CONTENTS,
  RUN as RUN_DETAIL,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { openTab } from "./actions"
import { UrlSync } from "./UrlSync"
import WorkspaceShell from "./WorkspaceShell"
// Warm the run tab's lazy chunk, whose on-demand transform would blow the findBy budget.
import "@/features/runs/RunPage"

const RUN: RunSummary = {
  id: "r1",
  status: "RUNNING",
  study_id: null,
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile: "config/a.yaml",
  backend: { id: "b1", name: "local", is_active: true },
  created_at: "2026-01-01T00:00:00Z",
  project_id: "A",
  effective_role: "owner",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
}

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

let fetchStub: FetchStub
let runsEnabled = true

beforeEach(() => {
  runsEnabled = true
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

function renderAt(path: string, shell = false) {
  const router = createMemoryRouter(
    [
      {
        path: "/projects/:projectId/*",
        element: shell ? (
          <WorkspaceShell chat={() => null} />
        ) : (
          <>
            <UrlSync />
            <EditorArea />
          </>
        ),
      },
    ],
    { initialEntries: [path] },
  )
  render(
    <QueryClientProvider client={testQueryClient()}>
      <AuthContext.Provider value={{ ...AUTH, runsEnabled }}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return router
}

describe("workspace page routing", () => {
  it("treats the withdrawn overview route as not found, keeping the URL and no tab", async () => {
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/overview")
    })

    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    expect(router.state.location.pathname).toBe("/projects/A/overview")
  })

  it("opens a run URL as a tab beside an open network tab, and back restores the network", async () => {
    fetchStub.route("/api/v1/runs/r1", { ...RUN_DETAIL, id: "r1", project_id: "A", status: "RUNNING" })
    runsEnabled = false
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r1")
    })

    // Runs are disabled here, so the run tab settles on this state rather than
    // the run itself.
    expect(await screen.findByText("Runs unavailable")).toBeInTheDocument()
    expect(screen.getAllByRole("tab")).toHaveLength(2)
    expect(router.state.location.pathname).toBe("/projects/A/runs/r1")

    // The strip tab itself fetches the run independently of the panel, so it
    // still shows the status glyph whatever the panel shows.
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

    act(() => useTabStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r1")
    })

    // The accessible name/title live on the dot itself (its svg <title>, not a
    // wrapping span), so an outer span's title attribute winning by accident
    // would not be caught here.
    expect(
      await within(editorTabStrip()).findByRole("img", { name: "Failed: exceeded max duration" }),
    ).toBeInTheDocument()
  })

  it("closes the tab of a run that 404s and falls back to the remaining tab", async () => {
    fetchStub.route("/api/v1/runs/r9", { detail: "Run not found" }, 404)
    const router = renderAt("/projects/A")
    act(() => useTabStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r9")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/networks/n1"))
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1)
    expect(useTabStore.getState().projects.A.groups[0].entries.map((e) => e.key)).toEqual(["network:n1"])
  })

  it("opens a foreign descriptor in its own project", async () => {
    fetchStub.route("/api/v1/runs/r2", { ...RUN_DETAIL, id: "r2", project_id: "B" })
    const router = renderAt("/projects/A")

    act(() => openTab({ kind: "run", runId: "r2", projectId: "B" }))

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/B/runs/r2"))
    await waitFor(() => {
      const b = useTabStore.getState().projects.B
      expect(b?.groups[0].entries.map((e) => e.key)).toEqual(["run:r2"])
    })
    expect(useTabStore.getState().projects.A.groups.every((g) => g.entries.length === 0)).toBe(true)
  })

  it("follows a second redirect issued before the first one arrives", async () => {
    fetchStub.route("/api/v1/runs/r2", { ...RUN_DETAIL, id: "r2", project_id: "B" })
    fetchStub.route("/api/v1/runs/r3", { ...RUN_DETAIL, id: "r3", project_id: "C" })
    const router = renderAt("/projects/A")

    await act(async () => {
      openTab({ kind: "run", runId: "r2", projectId: "B" })
      await Promise.resolve()
      openTab({ kind: "run", runId: "r3", projectId: "C" })
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/C/runs/r3"))
  })

  it("shows not found for a project that 404s and drops its slice", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    useTabStore.setState({
      projects: {
        Z: {
          groups: [
            {
              id: "g1",
              entries: [{ key: "network:n1", desc: { kind: "network", path: "n1", projectId: "Z" }, state: { fields: {}, scratch: {} } }],
              activeKey: "network:n1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    renderAt("/projects/Z", true)

    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    await waitFor(() => expect(useTabStore.getState().projects.Z).toBeUndefined())
    expect(localStorage.getItem("pypsa-workspace") ?? "").not.toContain('"Z"')
  })

  it("still canonicalizes the bare project route to the focused tab", async () => {
    const router = renderAt("/projects/A")
    expect(useTabStore.getState().activeProjectId).toBe("A")

    act(() => useTabStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/networks/n1"))
  })

  it("keeps a deep link's fields when it is redirected to the artifact's home project", async () => {
    fetchStub.route("/api/v1/runs/r9", { ...RUN_DETAIL, id: "r9", project_id: "B" })
    const router = renderAt("/projects/A")

    await act(async () => {
      await router.navigate("/projects/A/runs/r9?section=jobs&job=3")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/B/runs/r9"))
    expect(router.state.location.search).toBe("?section=jobs&job=3")
    await waitFor(() =>
      expect(useTabStore.getState().projects.B?.groups[0].entries.map((e) => e.key)).toEqual(["run:r9"]),
    )
    expect(useTabStore.getState().projects.A.groups.every((g) => g.entries.length === 0)).toBe(true)
  })
})
