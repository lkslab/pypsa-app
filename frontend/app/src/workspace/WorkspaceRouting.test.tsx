/**
 * URL <-> tab store routing through the real UrlSync bridge. A run URL becomes
 * a run tab like any other artifact, and an unresolvable route keeps its URL
 * and shows "not found".
 */
import { act, screen, waitFor, within } from "@testing-library/react"
import {
  Route,
  Routes,
  useLocation,
  useNavigate,
  type NavigateFunction,
  type Location,
} from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { EditorArea } from "./EditorArea"
import type { RunSummary } from "@/lib/api/types"
import { useTabStore } from "./store"
import {
  editorTabStrip,
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  NETWORK_ENTRY,
  LIST_META,
  RUN as RUN_DETAIL,
  PROJECT,
  RUN_JOBS,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { openTab } from "./actions"
import { AppShell } from "@/shell/AppShell"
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
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  cancelled_for_budget: false,
}

let fetchStub: FetchStub
let runsEnabled = true

beforeEach(() => {
  runsEnabled = true
  fetchStub = stubFetch()
  routeProject(
    fetchStub,
    {
      ...PROJECT,
      id: "A",
      name: "Alpha",
      effective_role: "owner",
      workflow_url: "https://github.com/PyPSA/pypsa-eur",
    },
    { contents: { ...EMPTY_CONTENTS, runs: [RUN] } },
  )
  fetchStub.route("/api/v1/projects/A/workflow", {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: null,
    branch: null,
  })
  fetchStub.route("/api/v1/projects/A/networks/detail", {
    ...NETWORK_ENTRY,
    effective_role: "owner",
  })
  // The network tab opens on Results: an empty board for it to read.
  fetchStub.route("/api/v1/projects/A/boards/network", {
    scope_kind: "network",
    scope_id: "results/networks/base.record",
    name: "base",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  // The explorer's Map row counts the layers of each project's map board.
  fetchStub.route("/api/v1/projects/A/boards/map", emptyMapBoard("A"))
  fetchStub.route("/api/v1/projects/B/boards/map", emptyMapBoard("B"))
  fetchStub.route("/api/v1/projects/C/boards/map", emptyMapBoard("C"))
  fetchStub.route("/api/v1/projects/A/networks/map", EMPTY_MAP_GEO)
  fetchStub.route("/api/v1/projects/A/networks/map/sources", EMPTY_MAP_SOURCES)
  fetchStub.route("/api/v1/projects/A/networks/components/Carrier", {
    columns: [],
    attributes: {},
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  fetchStub.route("/api/v1/projects/", { data: [], meta: LIST_META })
  // Project Z does not exist: everything under it answers the way the server does.
  for (const sub of ["", "/networks", "/contents", "/boards/network", "/boards/map"]) {
    fetchStub.route(`/api/v1/projects/Z${sub}`, { detail: "Project not found" }, 404)
  }
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const emptyMapBoard = (id: string) => ({
  scope_kind: "map" as const,
  scope_id: id,
  name: "Map",
  version: "v1",
  figures: [],
  hidden: [],
  skipped: [],
})

/** What the tests drive and read of the router: navigate, and where it currently is. */
interface RouterProbe {
  navigate: NavigateFunction
  state: { location: Location }
}

function renderAt(path: string, shell = false, withAppShell = false): RouterProbe {
  const probe = {} as RouterProbe
  function Probe() {
    probe.navigate = useNavigate()
    const location = useLocation()
    probe.state = { location }
    return null
  }
  const element = shell ? (
    <WorkspaceShell chat={() => null} />
  ) : (
    <>
      <UrlSync />
      <EditorArea />
    </>
  )
  const page = <Route path="/projects/:projectId/*" element={element} />
  renderApp(
    <>
      <Probe />
      <Routes>{withAppShell ? <Route element={<AppShell />}>{page}</Route> : page}</Routes>
    </>,
    { route: path, stub: fetchStub, auth: { version: { runs_enabled: runsEnabled } } },
  )
  return probe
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
    fetchStub.route("/api/v1/runs/r1", {
      ...RUN_DETAIL,
      id: "r1",
      project_id: "A",
      status: "RUNNING",
    })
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
    fetchStub.route("/api/v1/runs/r1", { ...RUN_DETAIL, id: "r1", project_id: "A" })
    fetchStub.route("/api/v1/runs/r9", { detail: "Run not found" }, 404)
    const router = renderAt("/projects/A")
    act(() => useTabStore.getState().open({ kind: "run", runId: "r1", projectId: "A" }))
    await within(editorTabStrip()).findByRole("tab")

    await act(async () => {
      await router.navigate("/projects/A/runs/r9")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A/runs/r1"))
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1)
    expect(useTabStore.getState().projects.A.groups[0].entries.map((e) => e.key)).toEqual([
      "run:r1",
    ])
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
              entries: [
                {
                  key: "network:n1",
                  desc: { kind: "network", path: "n1", projectId: "Z" },
                  state: { fields: {}, scratch: {} },
                },
              ],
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

  it("lets the workspace boundary handle a project 404 beneath the app shell", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    useTabStore.setState({
      projects: {
        Z: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "network:n1",
                  desc: { kind: "network", path: "n1", projectId: "Z" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "network:n1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    fetchStub.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderAt("/projects/Z", true, true)

    // The workspace boundary's link variant, not the app-wide outline page.
    const link = await screen.findByRole("link", { name: "Go to projects" })
    expect(link.className).toContain("underline")
    await waitFor(() => expect(useTabStore.getState().projects.Z).toBeUndefined())
    expect(screen.getByRole("navigation", { name: /breadcrumb/i })).toBeInTheDocument()
  })

  it("resets the workspace boundary when the project changes", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    const router = renderAt("/projects/Z", true)
    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    await act(() => router.navigate("/projects/A"))
    await waitFor(() => expect(screen.queryByText(/not found/i)).not.toBeInTheDocument())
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
    fetchStub.route("/api/v1/runs/r9/jobs", RUN_JOBS)
    const router = renderAt("/projects/A")

    await act(async () => {
      await router.navigate("/projects/A/runs/r9?section=execution&job=3")
    })

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/B/runs/r9"))
    expect(router.state.location.search).toBe("?section=execution&job=3")
    await waitFor(() =>
      expect(useTabStore.getState().projects.B?.groups[0].entries.map((e) => e.key)).toEqual([
        "run:r9",
      ]),
    )
    expect(useTabStore.getState().projects.A.groups.every((g) => g.entries.length === 0)).toBe(true)
  })
})
