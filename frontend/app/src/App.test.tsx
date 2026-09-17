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
// Warm the lazy page chunks: a redirect only commits once its target chunk has
// loaded, and vitest's on-demand transform would blow the waitFor budget.
import "@/features/networks/NetworksListPage"
import "@/features/networks/NetworkPage"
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
  http.route("/api/v1/networks/", { data: [], meta: { ...LIST_META, owners: [] } })
  http.route("/api/v1/reports/", [])
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  // The page reads the owner to decide what it may offer, so a network without
  // one crashes the render before any assertion gets a chance.
  http.route("/api/v1/networks/n1", {
    id: "n1",
    name: "",
    filename: "n1.nc",
    created_at: "2026-01-01T00:00:00Z",
    project_id: "p1",
    effective_role: "editor",
    record_missing: false,
    owner: { id: "u1", username: "alice" },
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

  it("opens a network link on the standalone page, without redirecting away", async () => {
    setup("/networks/n1?view=tables")
    expect(await screen.findByText(/no components/i, undefined, { timeout: 5000 })).toBeInTheDocument()
    expect(location()).toBe("/networks/n1?view=tables")
  })

  it("renders the map lens for ?view=map instead of crashing", async () => {
    setup("/networks/n1?view=map")
    expect(
      await screen.findByRole("button", { name: "Select carrier" }, { timeout: 5000 }),
    ).toBeInTheDocument()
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

  it("titles the tab from the section a page sits in", async () => {
    setup("/networks")
    await waitFor(() => expect(document.title).toBe("Networks · PyPSA App"), { timeout: 5000 })
  })

  it("lets a network name the tab once it has loaded", async () => {
    setup("/networks/n1")
    await waitFor(() => expect(document.title).toBe("n1.nc · PyPSA App"), { timeout: 5000 })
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

describe("AppRoutes mis-filed artifacts", () => {
  // A project workspace with nothing open hands the whole frame to the chat, so
  // a genuinely fresh project shows "not found" in the editor only once a
  // location the editor is already showing something for loses its tab. This
  // is a pre-existing gap in the empty-frame rule (WorkspaceFrame/EditorArea),
  // not a permanent design choice — tracked, not fixed, here.
  // Isolated to this block so it never bleeds into the run-tab tests below.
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
    // skips — otherwise the URL settles correctly but the tab never opens.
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
        owner: { id: "u1", username: "alice" },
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

// A literal id keeps the routes below schema-checked against RunResponse; a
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
