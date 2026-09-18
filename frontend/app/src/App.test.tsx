/**
 * The route table is the app's public address space. The redirects, the root
 * and the bare admin path are contracts with bookmarks, so they are pinned here.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import { useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth-provider"
import { useTabStore } from "@/stores/tabs"
import {
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  LIST_META,
  ME,
  RUN,
  RUN_JOBS,
  stubFetch,
  testQueryClient,
  VERSION,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import { AppRoutes } from "./App"
// Warm the lazy page chunks. A redirect only commits once its target chunk has
// loaded, and vitest's on-demand transform would blow the waitFor budget.
import "@/features/projects/ProjectsListPage"
import "@/features/workspace/WorkspaceShell"
import "@/features/runs/RunTab"

// The logs tab opens an EventSource, which jsdom does not implement.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  Toaster: () => null,
}))

// The list pages scroll inside a Base UI scroll area, which asks its viewport
// for running animations on a timer that outlives the test. jsdom has no Web
// Animations, and the throw would surface as an unhandled error.
Element.prototype.getAnimations ??= () => []

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  document.title = "PyPSA App"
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
  http.route("/api/v1/version/", VERSION)
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/networks/", { data: [], meta: { ...LIST_META } })
  http.route("/api/v1/reports/", [])
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route("/api/v1/networks/n1", {
    id: "n1",
    name: "",
    filename: "n1.nc",
    created_at: "2026-01-01T00:00:00Z",
    project_id: "p1",
    effective_role: "editor",
    record_missing: false,
  })
  http.route("/api/v1/networks/n1/components/Carrier", {
    columns: [],
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  http.route("/api/v1/networks/n1/map", EMPTY_MAP_GEO)
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })
  http.route("/api/v1/projects/p1/contents", EMPTY_CONTENTS)
  extra?.(http)

  const Wrapper = wrapper(testQueryClient(), [path])
  render(
    <Wrapper>
      <AuthProvider>
        <AppRoutes />
        <LocationProbe />
      </AuthProvider>
    </Wrapper>,
  )
}

const location = () => screen.getByTestId("location").textContent

describe("AppRoutes", () => {
  it("sends the root to the projects list", async () => {
    setup("/")
    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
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
    expect(
      await screen.findByText(/assistant is not configured/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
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
    await waitFor(() => expect(location()).toBe("/admin/users"), { timeout: 5000 })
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

  it("titles the runs list All runs", async () => {
    setup("/runs")
    await waitFor(() => expect(document.title).toBe("All runs · PyPSA App"), { timeout: 5000 })
  })
})

/** A minimal project row, named for the switcher, list-endpoint shaped. */
const projectRow = (id: string, name: string) => ({
  id,
  name,
  effective_role: "owner" as const,
  instance_visible: false,
  is_personal: false,
  via_admin: false,
  path_missing: false,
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
  it("shows the switcher naming the project and the four category headings on a network route", async () => {
    setup("/projects/p1/networks/n1", (h) => {
      h.route("/api/v1/projects/", { data: [projectRow("p1", "Acme")], meta: { ...LIST_META, total: 1, count: 1 } })
    })

    const sidebar = await sidebarInner()
    await within(sidebar).findByRole("button", { name: "Acme" })
    for (const heading of ["Networks", "Runs", "Reports", "Chats"]) {
      expect(within(sidebar).getByRole("button", { name: heading })).toBeInTheDocument()
    }
  })

  it("reads Open a project off a project route, with no category heading and the All runs row still there", async () => {
    setup("/settings", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
    })

    const sidebar = await sidebarInner()
    await within(sidebar).findByRole("button", { name: "Open a project" })
    expect(within(sidebar).getByRole("link", { name: "All runs" })).toBeInTheDocument()
    for (const heading of ["Networks", "Runs", "Reports", "Chats"]) {
      expect(within(sidebar).queryByRole("button", { name: heading })).not.toBeInTheDocument()
    }
  })

  it("shows nothing below the switcher on the runs list route and fires no /contents request", async () => {
    setup("/runs", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
    })

    const sidebar = await sidebarInner()
    await within(sidebar).findByRole("button", { name: "Open a project" })
    for (const heading of ["Networks", "Runs", "Reports", "Chats"]) {
      expect(within(sidebar).queryByRole("button", { name: heading })).not.toBeInTheDocument()
    }
    expect(http.requests.some((r) => r.path.includes("/contents"))).toBe(false)
  })
})

describe("AppRoutes mis-filed artifacts", () => {
  // A project workspace with nothing open hands the whole frame to the chat, so
  // a genuinely fresh project shows "not found" in the editor only once a
  // location the editor is already showing something for loses its tab. This is
  // a pre-existing gap in the empty-frame rule (WorkspaceFrame/EditorArea), not
  // fixed here. Isolated to this block so it never bleeds into the run-tab tests below.
  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })
  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("redirects a network opened under the wrong project to its own", async () => {
    setup("/projects/p2/networks/n1?view=tables", (h) => {
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/networks/n1?view=tables"), { timeout: 5000 })
    // The redirect must land as an arrival the store absorbs, not an echo it
    // skips, otherwise the URL settles correctly but the tab never opens.
    await waitFor(
      () =>
        expect(
          within(screen.getByRole("tablist")).getByRole("tab", { name: /n1\.nc/ }),
        ).toBeInTheDocument(),
      { timeout: 5000 },
    )
  })

  it("redirects a report opened under the wrong project to its own", async () => {
    setup("/projects/p2/reports/r1", (h) => {
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
      h.route("/api/v1/reports/r1", {
        id: "r1",
        name: "Findings",
        project_id: "p1",
        network_ids: [],
        content: { sections: [] },
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/reports/r1"), { timeout: 5000 })
    await waitFor(
      () =>
        expect(
          within(screen.getByRole("tablist")).getByRole("tab", { name: /Findings/ }),
        ).toBeInTheDocument(),
      { timeout: 5000 },
    )
  })

  it("redirects a run opened under the wrong project to its own", async () => {
    setup("/projects/p2/runs/j1", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
      h.route("/api/v1/runs/j1", RUN)
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/runs/j1"), { timeout: 5000 })
    await waitFor(
      () =>
        expect(
          within(screen.getByRole("tablist")).getByRole("tab", { name: /pypsa-eur/ }),
        ).toBeInTheDocument(),
      { timeout: 5000 },
    )
  })

  it("keeps the URL and shows not found for a network that answers 404", async () => {
    // An already-open tab, so the workspace has something to show and the
    // missing network's "not found" appears in the editor rather than being
    // hidden behind the chat panel's own empty-workspace placeholder.
    useTabStore.setState({
      projects: {
        p1: {
          groups: [
            {
              id: "g1",
              entries: [{ key: "changes", desc: { kind: "changes" }, state: {} }],
              activeKey: "changes",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    setup("/projects/p1/networks/n404", (h) => {
      h.route("/api/v1/networks/n404", { detail: "Not found" }, 404)
    })
    expect(await screen.findByText(/page not found/i, undefined, { timeout: 5000 })).toBeInTheDocument()
    expect(location()).toBe("/projects/p1/networks/n404")
  })

  it("opens the tab for a network naming this project even when contents cannot be read", async () => {
    setup("/projects/p1/networks/n1", (h) => {
      h.route("/api/v1/projects/p1/contents", { detail: "Server error" }, 500)
    })
    await waitFor(
      () => expect(within(screen.getByRole("tablist")).getAllByRole("tab")).toHaveLength(1),
      { timeout: 5000 },
    )
  })
})

// A literal id keeps the routes below schema-checked against RunResponse, a
// template built from RUN.id would widen to `string` and lose that.
const RUN_ID = "j1"

/** A project's contents entry for RUN, the membership check a run tab gates on. */
const runRef = (over: Partial<{ status: typeof RUN.status; configfile: string | null }> = {}) => ({
  id: RUN_ID,
  workflow: RUN.workflow,
  status: RUN.status,
  configfile: null,
  ...over,
})

describe("AppRoutes run tabs", () => {
  // The store is module-level and persisted, so a run tab's section state would
  // otherwise carry from one test into the next.
  beforeEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })
  afterEach(() => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
  })

  it("shows a run's identity bar inside a tab strip", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, RUN)
      h.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, runs: [runRef()] })
    })

    // The run's own label renders both in the workspace tab strip and the
    // identity bar, so more than one match is expected here.
    expect(await screen.findAllByText("pypsa-eur")).not.toHaveLength(0)
    // The workspace's own tab strip and the run's section tabs both render.
    expect(screen.getAllByRole("tablist")).toHaveLength(2)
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

    expect(await screen.findByRole("tab", { name: /config/i })).toHaveAttribute("aria-selected", "true")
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
    })
    await screen.findAllByText("pypsa-eur")

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    await waitFor(() => expect(location()).toBe(`/projects/p1/runs/${RUN_ID}?section=outputs`))
    // A refinement of the same tab replaces, it never pushes a new entry.
    expect(screen.getByTestId("navtype").textContent).toBe("REPLACE")
  })

  it("opens the job drawer for ?section=jobs&job=1", async () => {
    setup(`/projects/p1/runs/${RUN_ID}?section=jobs&job=1`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, status: "COMPLETED" })
      h.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ status: "COMPLETED" })],
      })
    })

    // Job 1's rule as the opened drawer's sheet title.
    expect(await screen.findByRole("heading", { name: "per_sample" })).toBeInTheDocument()
  })

  it("holds exactly two breadcrumb items for a run tab, Projects and the project name", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, RUN)
      h.route("/api/v1/projects/p1", {
        id: "p1",
        name: "Acme",
        effective_role: "owner",
        instance_visible: false,
        is_personal: false,
        via_admin: false,
        path_missing: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
      h.route("/api/v1/projects/p1/contents", { ...EMPTY_CONTENTS, runs: [runRef()] })
    })

    await screen.findAllByText("pypsa-eur")
    const nav = screen.getByRole("navigation", { name: /breadcrumb/i })
    await waitFor(() => expect(within(nav).getAllByRole("listitem")).toHaveLength(2))
    expect(within(nav).getByRole("link", { name: "Projects" })).toBeInTheDocument()
    expect(within(nav).getByText("Acme")).toBeInTheDocument()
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
        is_personal: false,
        via_admin: false,
        path_missing: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ configfile: "config/test/config.validator.yaml" })],
      })
    })

    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Acme · PyPSA App"), {
      timeout: 5000,
    })
  })
})
