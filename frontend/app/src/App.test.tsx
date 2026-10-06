/**
 * The route table is the app's public address space. The redirects, the root
 * and the bare admin path are contracts with bookmarks, so they are pinned here.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import { useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useNewChatIntent } from "@/features/assistant/new-chat"
import { AuthProvider } from "@/stores/auth-provider"
import { useLastSettingsSection } from "@/features/settings/sections"
import { useDialogStore } from "@/stores/dialogs"
import { useFirstChatHandoff } from "@/stores/first-chat-handoff"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import {
  editorTabStrip,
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
import "@/features/runs/RunPage"
import "@/features/settings/SettingsDialog"
import "@/test/jsdom-shims"

// `toast` is callable itself (a bare "Not implemented" notice) as well as
// carrying the success/error/warning/info methods other routes under test use.
vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
  Toaster: () => null,
}))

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
  http.route("/api/v1/projects/p1/workflow", {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: "0123456789abcdef",
    branch: "main",
  })
  extra?.(http)

  const client = testQueryClient()
  const Wrapper = wrapper(client, [path])
  render(
    <Wrapper>
      <AuthProvider>
        <AppRoutes />
        <LocationProbe />
      </AuthProvider>
    </Wrapper>,
  )
  return client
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

  it("says so on the withdrawn runs list route", async () => {
    setup("/runs")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })
})

describe("AppRoutes settings deep link", () => {
  const settingsDialog = () =>
    screen.findByRole("dialog", { name: "Settings" }, { timeout: 5000 })

  it.each([
    ["/settings", "General"],
    ["/settings/about", "About"],
    ["/settings/bogus", "General"],
  ])("lands %s on home with the Settings dialog at %s", async (path, section) => {
    setup(path)
    const dialog = await settingsDialog()
    expect(within(dialog).getByRole("button", { current: "page" })).toHaveTextContent(section)
    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })
})

/** A project-less account with the assistant ready gets the composer instead of the plain redirect, everyone else keeps today's landing. */
describe("AppRoutes zero-projects landing", () => {
  afterEach(() => {
    useFirstChatHandoff.setState({ handoff: null })
  })

  it("shows the project-less composer when there are no projects and the assistant is ready", async () => {
    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
    })

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(location()).toBe("/")
  })

  it("still redirects to the projects list when a project already exists", async () => {
    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", {
        data: [projectRow("p1", "Acme")],
        meta: { ...LIST_META, total: 1, count: 1 },
      })
    })

    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })

  it("still redirects when the assistant is unconfigured, even with no projects", async () => {
    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "unconfigured" })
    })

    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })

  it("still redirects when the assistant is unavailable, even with no projects", async () => {
    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "unavailable" })
    })

    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
  })

  it("falls through to the projects redirect when the project-list fetch errors, rather than showing the composer", async () => {
    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", { detail: "Server error" }, 500)
    })

    await waitFor(() => expect(location()).toBe("/projects"), { timeout: 5000 })
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
  })

  /**
   * Guards against the refetch from the first send's own project creation
   * unmounting the composer, and stranding the typed message, while the
   * session create it kicked off is still in flight.
   */
  it("keeps the composer mounted through the first send, handing off only once the session lands", async () => {
    const NEW_ID = "66666666-6666-6666-6666-666666666666"
    const SESSION_ID = "session-1"
    let listCalls = 0

    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      // First call returns zero projects for the mount, second returns the new
      // project for the refetch this test races.
      h.route("/api/v1/projects/", () => {
        listCalls += 1
        return listCalls === 1
          ? { data: [], meta: { ...LIST_META, total: 0 } }
          : { data: [projectRow(NEW_ID, "Untitled project 1")], meta: { ...LIST_META, total: 1, count: 1 } }
      })
      h.route(`/api/v1/projects/${NEW_ID}`, {
        ...POPULATED_PROJECT,
        id: NEW_ID,
        name: "Untitled project 1",
        name_is_default: true,
      })
      h.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
      h.route("/api/v1/agent/sessions/", (request) =>
        request.method === "POST"
          ? {
              id: SESSION_ID,
              name: null,
              model: "model-a",
              project_id: NEW_ID,
              live_message_id: null,
              monitors: [],
              created_at: "2026-01-01T00:00:00Z",
              updated_at: "2026-01-01T00:00:00Z",
            }
          : [],
      )
    })

    await screen.findByRole("heading", { name: "Where would you like to start?" }, { timeout: 5000 })

    // Hold the session create in flight so the project-list refetch has every
    // chance to land first.
    let releaseSession!: () => void
    const sessionGate = new Promise<void>((resolve) => {
      releaseSession = resolve
    })
    const inner = globalThis.fetch
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method === "POST" && new URL(request.url).pathname === "/api/v1/agent/sessions/") {
          await sessionGate
        }
        return inner(input, init)
      }),
    )

    http.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner" as const,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: true,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.type(screen.getByRole("textbox"), "Let's get started")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    // Refetch lands (total flips to one) while the session create is still
    // gated open.
    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "GET" && r.path === "/api/v1/projects/"),
      ).toHaveLength(2),
    )
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(
      screen.getByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(location()).toBe("/")
    expect(useFirstChatHandoff.getState().handoff).toBeNull()

    releaseSession()

    // Checked as early as possible: once the workspace mounts behind the
    // navigate below, ProjectAssistantPanel consumes and clears this same
    // handoff, so the assertion has to catch onStarted's own write rather
    // than waiting on the location change it triggers.
    await waitFor(() =>
      expect(useFirstChatHandoff.getState().handoff).toEqual({
        projectId: NEW_ID,
        sessionId: SESSION_ID,
        message: "Let's get started",
      }),
    )

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`), { timeout: 5000 })
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(1)
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
    ).toHaveLength(1)
  })

  /**
   * The Major regression this pins: a failed session create must not strand
   * the composer. The project-list refetch (from the project creation the
   * failed send kicked off) flips total to one before the session create
   * rejects, so the old "sending" mirror alone would unmount the composer
   * right as it needs to report the failure and let the user retry.
   */
  it("keeps the composer mounted and the typed message intact after a failed session create, and does not re-create the project on retry", async () => {
    const NEW_ID = "77777777-7777-7777-7777-777777777777"
    let listCalls = 0

    setup("/", (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      // First call returns zero projects for the mount, later calls return the
      // new project for the refetch this test races against the failure.
      h.route("/api/v1/projects/", () => {
        listCalls += 1
        return listCalls === 1
          ? { data: [], meta: { ...LIST_META, total: 0 } }
          : { data: [projectRow(NEW_ID, "Untitled project 1")], meta: { ...LIST_META, total: 1, count: 1 } }
      })
      h.route("/api/v1/agent/sessions/", { detail: "Session limit reached" }, 500)
    })

    await screen.findByRole("heading", { name: "Where would you like to start?" }, { timeout: 5000 })

    // Hold the session create in flight so the project-list refetch has every
    // chance to land first, then let it through to fail.
    let releaseSession!: () => void
    const sessionGate = new Promise<void>((resolve) => {
      releaseSession = resolve
    })
    const inner = globalThis.fetch
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method === "POST" && new URL(request.url).pathname === "/api/v1/agent/sessions/") {
          await sessionGate
        }
        return inner(input, init)
      }),
    )

    http.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner" as const,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: true,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.type(screen.getByRole("textbox"), "Let's get started")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    // Refetch lands (total flips to one) while the session create is still
    // gated open.
    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "GET" && r.path === "/api/v1/projects/"),
      ).toHaveLength(2),
    )

    releaseSession()

    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
      ).toHaveLength(1),
    )

    // The composer stays put with the typed message intact, not stranded on a
    // navigate to the projects list.
    expect(
      screen.getByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(screen.getByRole("textbox")).toHaveValue("Let's get started")
    expect(location()).toBe("/")

    // Retry: the composer's createdProjectId ref reuses the first project
    // rather than asking createProject again.
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).not.toBeDisabled())
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
      ).toHaveLength(2),
    )
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(1)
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
    setup("/projects/p1/networks/n1", (h) => {
      h.route("/api/v1/projects/", { data: [projectRow("p1", "Acme")], meta: { ...LIST_META, total: 1, count: 1 } })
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
  networks: [{ id: "n1", name: "Base network", source_run_id: null }],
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
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      network_ids: [],
    },
  ],
  sessions: [],
}

describe("AppRoutes bare project route", () => {
  // A preceding suite's project route (e.g. AppRoutes sidebar's own
  // /projects/p1/networks/n1 setup) persists an open tab for p1 into the tab
  // store's localStorage-backed slice, which would otherwise make the editor
  // non-empty here and split the frame these tests want filled. Reset before
  // and after.
  const resetStores = () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    useDialogStore.setState({ open: null })
    useWorkspaceLayout.setState({ chat: false })
    useNewChatIntent.setState({ projectId: null })
  }
  beforeEach(resetStores)
  afterEach(resetStores)

  it("keeps the chat filling the frame for a populated project with no open tab", async () => {
    setup("/projects/p1", (h) => {
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/projects/p1/contents", POPULATED_CONTENTS)
    })

    expect(
      await screen.findByText(/assistant is not configured/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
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
    const composer = await screen.findByRole("textbox", undefined, { timeout: 5000 })
    await userEvent.type(composer, "Half a thought")

    const sidebar = await sidebarInner()
    await userEvent.click(within(sidebar).getByRole("button", { name: "Settings" }))
    await screen.findByRole("dialog", { name: "Settings" }, { timeout: 5000 })
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())

    expect(screen.getByRole("textbox")).toBe(composer)
    expect(composer).toHaveValue("Half a thought")
    expect(location()).toBe("/projects/p1")
  })

  it("lands New project on the bare project route, chat filling, no dialog", async () => {
    const NEW_ID = "44444444-4444-4444-4444-444444444444"
    setup("/projects", (h) => {
      h.route(`/api/v1/projects/${NEW_ID}`, {
        ...POPULATED_PROJECT,
        id: NEW_ID,
        name: "Untitled project 1",
        name_is_default: true,
      })
      h.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
    })
    const { default: userEvent } = await import("@testing-library/user-event")
    const [launcher] = await screen.findAllByRole("button", { name: /^new project$/i })
    http.reply({ ...POPULATED_PROJECT, id: NEW_ID, name: "Untitled project 1", name_is_default: true })

    await userEvent.click(launcher)

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`), { timeout: 5000 })
    expect(
      await screen.findByText(/assistant is not configured/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
    const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
    expect(post?.body).toEqual({})
    expect(useDialogStore.getState().open).toBeNull()
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  })

  it("renders no overview content on the withdrawn overview route, the chat filling instead", async () => {
    setup("/projects/p1/overview", (h) => {
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/projects/p1/contents", POPULATED_CONTENTS)
    })

    expect(
      await screen.findByText(/assistant is not configured/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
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
          within(editorTabStrip()).getByRole("tab", { name: /n1\.nc/ }),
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
        markdown: "",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
    })
    await waitFor(() => expect(location()).toBe("/projects/p1/reports/r1"), { timeout: 5000 })
    await waitFor(
      () =>
        expect(
          within(editorTabStrip()).getByRole("tab", { name: /Findings/ }),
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
    // The run's own section bar, present regardless of which section is active.
    expect(await screen.findByRole("tab", { name: /overview/i })).toBeInTheDocument()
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
              entries: [{ key: "report:r1", desc: { kind: "report", reportId: "r1" }, state: {} }],
              activeKey: "report:r1",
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
      () => expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1),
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
    expect(screen.getByRole("tab", { name: "Logs" })).toHaveAttribute("aria-selected", "true")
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
      // The Outputs section's workdir tree fetches this on mount.
      h.route("/api/v1/projects/p1/workdir", { path: "", entries: [] })
    })
    await screen.findByText(RUN.workflow)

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

  it("holds only Projects and the project in the breadcrumb, like every other tab", async () => {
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
    const nav = screen.getByRole("navigation", { name: /breadcrumb/i })
    await waitFor(() => expect(within(nav).getByText("Acme")).toBeInTheDocument())
    expect(within(nav).getAllByRole("listitem")).toHaveLength(2)
    expect(within(nav).getByRole("link", { name: "Projects" })).toBeInTheDocument()
    expect(within(nav).queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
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

    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Acme · PyPSA App"), {
      timeout: 5000,
    })
  })
})
