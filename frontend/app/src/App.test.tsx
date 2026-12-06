/**
 * The route table is the app's public address space. The redirects, the root
 * and the bare admin path are contracts with bookmarks, so they are pinned here.
 */
import { screen, waitFor, within } from "@testing-library/react"
import { useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useLastSettingsSection } from "@/features/settings"
import { useDialogStore } from "@/stores/dialogs"
import { DEFAULT_FRAME, useTabStore } from "@/workspace"
import {
  consoleJson,
  editorTabStrip,
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  LIST_META,
  ME,
  PROJECT,
  renderApp,
  RUN,
  RUN_JOBS,
  stubFetch,
  VERSION,
  type FetchStub,
  emptyMapBoard,
} from "@/test/query-harness"
import { AppRoutes } from "./App"
// Warm the lazy page chunks. A redirect only commits once its target chunk has
// loaded, and vitest's on-demand transform would blow the waitFor budget.
import "@/features/projects/ProjectsListPage"
import "@/workspace/WorkspaceShell"
import "@/features/runs/RunPage"
import "@/features/runs/sections"
import "@/features/settings/SettingsDialog"
import "@/test/jsdom-shims"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  document.title = "PyPSA App"
  // An open dialog leaves the page behind it inert, so none carries over.
  useDialogStore.setState({ open: null })
  useLastSettingsSection.setState({ last: null })
})

function LocationProbe() {
  const { pathname, search } = useLocation()
  const navType = useNavigationType()
  return (
    <>
      <div data-testid="location">{pathname + search}</div>
      <div data-testid="navtype">{navType}</div>
    </>
  )
}

const setup = (path: string, extra?: (http: FetchStub) => void) => {
  http.route("/api/v1/version/", { ...VERSION, agent: "unconfigured" })
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/reports/", [])
  http.route("/api/v1/agent/sessions/", [])
  http.route("/api/v1/agent/topics", [])
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route("/api/v1/models/", { default_model: "alpha", models: [] })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p2/networks", { data: [] })
  http.route("/api/v1/runs/j1/jobs", RUN_JOBS)
  http.route("/api/v1/projects/p1/networks/components/Carrier", {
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
  http.route("/api/v1/projects/p1/networks/map", EMPTY_MAP_GEO)
  http.route("/api/v1/projects/p1/networks/map/sources", EMPTY_MAP_SOURCES)
  // A network tab opens on Results: an empty board for it to read.
  http.route("/api/v1/projects/p1/boards/network", {
    scope_kind: "network",
    scope_id: "networks/n1.record",
    name: "n1",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  // A run tab watches its Inputs and Compare boards: empty ones for it to read.
  http.route("/api/v1/projects/p1/boards/compare", {
    scope_kind: "compare",
    scope_id: RUN_ID,
    name: "run",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  http.route("/api/v1/projects/p1/boards/run", {
    scope_kind: "run",
    scope_id: RUN_ID,
    name: "run",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })
  http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1" })
  http.route("/api/v1/projects/p2", { ...PROJECT, id: "p2" })
  http.route("/api/v1/projects/p1/contents", EMPTY_CONTENTS)
  http.route("/api/v1/projects/p1/boards/map", emptyMapBoard("p1"))
  http.route("/api/v1/projects/p2/boards/map", emptyMapBoard("p2"))
  http.route("/api/v1/projects/p1/workflow", {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: "0123456789abcdef",
    branch: "main",
  })
  extra?.(http)

  return renderApp(
    <>
      <AppRoutes />
      <LocationProbe />
    </>,
    { stub: http, route: path },
  ).client
}

const location = () => screen.getByTestId("location").textContent

describe("AppRoutes", () => {
  it("sends the root to the projects list", async () => {
    setup("/")
    await waitFor(() => expect(location()).toBe("/projects"))
  })

  it("says so on the withdrawn networks list route", async () => {
    setup("/networks")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/networks")
  })

  it("says so on the withdrawn standalone network route", async () => {
    setup("/networks/n1")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/networks/n1")
  })

  it("mounts the workspace under a project, chat filling the empty editor", async () => {
    setup("/projects/p1")
    expect(await screen.findByText(/enable a model/i)).toBeInTheDocument()
    expect(location()).toBe("/projects/p1")
  })

  it("says so on the withdrawn reports page", async () => {
    setup("/reports")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })

  it("says so on the withdrawn assistant page", async () => {
    setup("/assistant")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })

  it("sends the bare admin path to its first resource", async () => {
    setup("/admin")
    await waitFor(() => expect(location()).toBe("/admin/users"))
  })

  it("says so on a path nothing matches, keeping the URL", async () => {
    setup("/nonsense")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/nonsense")
  })

  it("titles a path nothing matches", async () => {
    setup("/nonsense")
    await waitFor(() => expect(document.title).toBe("Not found · PyPSA App"))
  })

  it("says so on the withdrawn standalone run route", async () => {
    setup("/runs/j1")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/runs/j1")
  })

  it("says so on the withdrawn runs list route", async () => {
    setup("/runs")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })
})

describe("AppRoutes settings paths", () => {
  it.each(["/settings", "/settings/about"])("renders NotFound at %s", async (path) => {
    setup(path)
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })
})

/** A minimal project row, named for the switcher, list-endpoint shaped. */
const projectRow = (id: string, name: string) => ({
  id,
  name,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

/** The sidebar's own root, mounted only once auth resolves past the loading spinner. */
const sidebarInner = () =>
  waitFor(() => {
    const el = document.querySelector('[data-slot="sidebar-inner"]')
    if (!el) throw new Error("sidebar not mounted yet")
    return el as HTMLElement
  })

describe("AppRoutes sidebar", () => {
  it("shows the switcher naming the project and the two category headings on a network route", async () => {
    setup("/projects/p1/networks/networks/n1.record", (h) => {
      h.route("/api/v1/projects/p1/networks/detail", {
        effective_role: "owner",
        name: "n1",
        origin: "upload",
        path: "networks/n1.record",
        state: "ready",
      })
      h.route("/api/v1/projects/", {
        data: [projectRow("p1", "Acme")],
        meta: { ...LIST_META, total: 1, count: 1 },
      })
    })

    const sidebar = await sidebarInner()
    const trigger = await within(sidebar).findByRole("button", { name: "Switch project" })
    expect(trigger).toHaveTextContent("Acme")
    for (const heading of ["Networks", "Reports"]) {
      expect(within(sidebar).getByRole("button", { name: heading })).toBeInTheDocument()
    }
  })

  it("reads Open a project off a project route, with no category heading", async () => {
    setup("/projects", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
    })

    const sidebar = await sidebarInner()
    await within(sidebar).findByRole("button", { name: "Open a project" })
    for (const heading of ["Networks", "Reports"]) {
      expect(within(sidebar).queryByRole("button", { name: heading })).not.toBeInTheDocument()
    }
  })
})

/** A pinned, populated project row, detail-endpoint shaped. */
const POPULATED_PROJECT = {
  id: "p1",
  name: "Acme",
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  workflow_url: "https://github.com/PyPSA/pypsa-eur",
  workflow_sha: "0123456789abcdef",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const POPULATED_CONTENTS = {
  runs: [
    {
      id: "j1",
      workflow: "https://github.com/PyPSA/pypsa-eur",
      status: "QUEUED" as const,
      configfile: null,
      created_at: "2026-01-01T00:00:00Z",
    },
  ],
  reports: [
    {
      id: "r1",
      name: "Findings",
      slug: "report",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      network_paths: [],
    },
  ],
  sessions: [],
  other_session_count: 0,
}

describe("AppRoutes bare project route", () => {
  // A preceding suite's project route (e.g. AppRoutes sidebar's own
  // /projects/p1/networks/... setup) persists an open tab for p1 into the tab
  // store's localStorage-backed slice, which would otherwise make the editor
  // non-empty here and split the frame these tests want filled. Reset before
  // and after.
  const resetStores = () => {
    useTabStore.setState({
      projects: {},
      activeProjectId: null,
      frame: { ...DEFAULT_FRAME, chat: false },
    })
    useDialogStore.setState({ open: null })
  }
  beforeEach(resetStores)
  afterEach(resetStores)

  it("keeps the chat filling the frame for a populated project with no open tab", async () => {
    setup("/projects/p1", (h) => {
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/projects/p1/contents", POPULATED_CONTENTS)
    })

    expect(await screen.findByText(/enable a model/i)).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Acme" })).not.toBeInTheDocument()
    expect(screen.queryByText("https://github.com/PyPSA/pypsa-eur")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Import network" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
  })

  it("keeps a half-typed message in the workspace composer across opening and closing Settings", async () => {
    setup("/projects/p1", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/agent/sessions/", [])
    })
    const { default: userEvent } = await import("@testing-library/user-event")
    const composer = await screen.findByRole("textbox")
    await userEvent.type(composer, "Half a thought")

    const sidebar = await sidebarInner()
    await userEvent.click(within(sidebar).getByRole("button", { name: "Settings" }))
    await screen.findByRole("dialog", { name: "Settings" })
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())

    expect(screen.getByRole("textbox")).toBe(composer)
    expect(composer).toHaveValue("Half a thought")
    expect(location()).toBe("/projects/p1")
  })

  it("lands Create project on the bare project route, chat filling, no dialog", async () => {
    const NEW_ID = "44444444-4444-4444-4444-444444444444"
    setup("/projects", (h) => {
      h.route(`/api/v1/projects/${NEW_ID}`, {
        ...POPULATED_PROJECT,
        id: NEW_ID,
        name: "Untitled project 1",
        name_is_default: true,
      })
      h.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
      h.route(`/api/v1/projects/${NEW_ID}/boards/map`, emptyMapBoard(NEW_ID))
      h.route(`/api/v1/projects/${NEW_ID}/networks`, { data: [] })
    })
    const { default: userEvent } = await import("@testing-library/user-event")
    const [launcher] = await screen.findAllByRole("button", { name: /^create project$/i })
    http.reply({
      ...POPULATED_PROJECT,
      id: NEW_ID,
      name: "Untitled project 1",
      name_is_default: true,
    })

    await userEvent.click(launcher)

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    expect(await screen.findByText(/enable a model/i)).toBeInTheDocument()
    const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
    expect(post?.body).toEqual({ model: "alpha" })
    expect(useDialogStore.getState().open).toBeNull()
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  })

  it("renders no overview content on the withdrawn overview route, the chat filling instead", async () => {
    setup("/projects/p1/overview", (h) => {
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/projects/p1/contents", POPULATED_CONTENTS)
    })

    expect(await screen.findByText(/enable a model/i)).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Acme" })).not.toBeInTheDocument()
    expect(screen.queryByText("https://github.com/PyPSA/pypsa-eur")).not.toBeInTheDocument()
    expect(location()).toBe("/projects/p1/overview")
  })
})

describe("AppRoutes mis-filed artifacts", () => {
  // An empty editor on a project route never shows a bare "not found" on its
  // own, the chat fills the whole frame there (AppRoutes bare project route
  // above). These tests preseed an open tab so the editor has something to
  // lose, which is what still surfaces the URL's own "not found". Isolated to
  // this block so it never bleeds into the run-tab tests below.
  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })
  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("redirects a report opened under the wrong project to its own", async () => {
    setup("/projects/p2/reports/r1", (h) => {
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
      h.route("/api/v1/reports/r1", {
        id: "r1",
        name: "Findings",
        slug: "report",
        project_id: "p1",
        markdown: "",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/reports/r1"))
    await waitFor(() =>
      expect(within(editorTabStrip()).getByRole("tab", { name: /Findings/ })).toBeInTheDocument(),
    )
  })

  it("redirects a run opened under the wrong project to its own", async () => {
    setup("/projects/p2/runs/j1", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
      h.route("/api/v1/projects/p2/networks", { data: [] })
      h.route("/api/v1/runs/j1", RUN)
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/runs/j1"))
    // The run's own section bar, present regardless of which section is active.
    expect(await screen.findByRole("tab", { name: /overview/i })).toBeInTheDocument()
  })

  it("closes the tab silently for a network path that answers 404 and falls back to the remaining tab", async () => {
    // A report tab is already open, so it is the tab the URL falls back to.
    useTabStore.setState({
      projects: {
        p1: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "report:r1",
                  desc: { kind: "report", reportId: "r1", projectId: "p1" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "report:r1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    setup("/projects/p1/networks/networks/n404.record", (h) => {
      h.route("/api/v1/projects/p1/networks/detail", { detail: "Network not found" }, 404)
      h.route("/api/v1/reports/r1", {
        id: "r1",
        name: "Findings",
        slug: "report",
        project_id: "p1",
        markdown: "",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/reports/r1"))
    expect(screen.queryByText(/network not found/i)).not.toBeInTheDocument()
    const tabs = within(editorTabStrip()).getAllByRole("tab")
    expect(tabs).toHaveLength(1)
    expect(tabs[0]).toHaveTextContent(/Findings/)
  })

  it("opens a network tab even when contents cannot be read", async () => {
    setup("/projects/p1/networks/networks/n1.record", (h) => {
      h.route("/api/v1/projects/p1/contents", { detail: "Server error" }, 500)
    })
    await waitFor(() => expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1))
  })
})

// A literal id keeps the routes below schema-checked against RunResponse, a
// template built from RUN.id would widen to `string` and lose that.
const RUN_ID = "j1"

/** A project's contents entry for RUN. */
const runRef = (over: Partial<{ status: typeof RUN.status; configfile: string | null }> = {}) => ({
  id: RUN_ID,
  workflow: RUN.workflow,
  status: RUN.status,
  configfile: null,
  created_at: RUN.created_at,
  ...over,
})

describe("AppRoutes run page", () => {
  it("renders the run inside an editor group, its tab labelled by the config basename", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, configfile: "config/test/config.validator.yaml" })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ configfile: "config/test/config.validator.yaml" })],
      })
    })

    // The strip tab's accessible name also carries the status glyph's label
    // ("Queued", RUN's default status), hence the regex over an exact string.
    expect(await screen.findByRole("tab", { name: /config\.validator\.yaml/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    // The section tabs wait on the run query, so they land after the strip tab.
    expect(await screen.findByRole("tab", { name: "Execution" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(location()).toBe(`/projects/p1/runs/${RUN_ID}`)
  })

  it("selects the Config tab from ?section=config and keeps the URL", async () => {
    setup(`/projects/p1/runs/${RUN_ID}?section=config`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, RUN)
      h.route(`/api/v1/runs/${RUN_ID}/config`, { detail: "No config snapshot" }, 404)
      h.route(`/api/v1/runs/${RUN_ID}/config/deviations`, { detail: "none" }, 404)
      h.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, runs: [runRef()] })
    })

    expect(await screen.findByRole("tab", { name: /config/i })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(location()).toBe(`/projects/p1/runs/${RUN_ID}?section=config`)
  })

  it("rewrites ?section= on a section click without adding a history entry", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, status: "COMPLETED" })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ status: "COMPLETED" })],
      })
      // The Outputs section's workdir tree fetches this on mount.
      h.route("/api/v1/projects/p1/workdir", { path: "", entries: [], stale: false })
    })
    await screen.findByText(RUN.workflow)

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    await waitFor(() => expect(location()).toBe(`/projects/p1/runs/${RUN_ID}?section=outputs`))
    // A refinement of the same tab replaces, it never pushes a new entry.
    expect(screen.getByTestId("navtype").textContent).toBe("REPLACE")
  })

  it("resolves ?section=jobs&job=1 to the Execution tab with the job picked", async () => {
    setup(`/projects/p1/runs/${RUN_ID}?section=jobs&job=1`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, status: "COMPLETED" })
      h.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
      h.route(`/api/v1/runs/${RUN_ID}/logs`, consoleJson(["line one"]))
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ status: "COMPLETED" })],
      })
    })

    expect(await screen.findByTestId("job-peek")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: /execution/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: /^jobs$/i })).toBeNull()
  })

  it("renders no breadcrumb on a desktop workspace, the tab strip is the header", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, RUN)
      h.route("/api/v1/projects/p1", {
        id: "p1",
        name: "Acme",
        effective_role: "owner",
        instance_visible: false,
        via_admin: false,
        path_missing: false,
        name_is_default: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
      h.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, runs: [runRef()] })
    })

    await screen.findByRole("tab", { name: /overview/i })
    expect(screen.queryByRole("navigation", { name: /breadcrumb/i })).not.toBeInTheDocument()
  })

  it("keeps the run page breadcrumb on mobile: Projects and the project name, no Runs crumb", async () => {
    const width = window.innerWidth
    window.innerWidth = 500
    try {
      setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
        h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
        h.route(`/api/v1/runs/${RUN_ID}`, RUN)
        h.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", name: "Acme" })
        h.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, runs: [runRef()] })
      })
      const nav = await screen.findByRole("navigation", { name: /breadcrumb/i })
      expect(within(nav).getByText("Projects")).toBeInTheDocument()
      expect(await within(nav).findByText("Acme")).toBeInTheDocument()
      expect(within(nav).queryByText("Runs")).not.toBeInTheDocument()
    } finally {
      window.innerWidth = width
    }
  })

  it("titles the tab from the run's config basename", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, configfile: "config/test/config.validator.yaml" })
      h.route("/api/v1/projects/p1", {
        id: "p1",
        name: "Acme",
        effective_role: "owner",
        instance_visible: false,
        via_admin: false,
        path_missing: false,
        name_is_default: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ configfile: "config/test/config.validator.yaml" })],
      })
    })

    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Acme · PyPSA App"))
  })
})
