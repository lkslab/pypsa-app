/**
 * The app shell's expanding sidebar. Fixed blocks divide it, the header's
 * logo, separator and project switcher, then Search, the body's explorer
 * (nothing off a project route), and the footer ending in the account
 * profile. These tests pin the block order, the gating, the edge rail
 * toggle, and the collapsed rail a refactor could quietly break.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  LIST_META,
  ME,
  PROJECT,
  VERSION,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { SidebarProvider } from "@/components/ui/sidebar"
import { useDialogStore } from "@/stores/dialogs"
import { useTabStore } from "@/workspace"
import { useShellStore } from "./store"
import { Sidebar } from "./Sidebar"

const mobile = vi.hoisted(() => ({ value: false }))

vi.mock("@/hooks/use-mobile", () => ({
  useIsMobile: () => mobile.value,
  isMobileViewport: () => mobile.value,
}))

let projectRows: { id: string; name: string }[] = []

let http: FetchStub

/** Route the session the real AuthProvider reads: an admin on a server with runs on. */
const ADMIN = { ...ME, username: "ada", email: "ada@example.com", role: "admin" as const }
function routeSession(version: Partial<typeof VERSION> = {}, me: typeof ME = ADMIN) {
  http.route("/api/v1/version/", { ...VERSION, runs_enabled: true, ...version })
  http.route("/api/v1/auth/me", me)
}

beforeEach(() => {
  http = stubFetch()
  routeSession()
  projectRows = []
  useTabStore.setState({ activeProjectId: null })
  localStorage.removeItem("pypsa-version-cache")
  mobile.value = false
  useDialogStore.setState({ open: null })
  useShellStore.setState({ desktopExpanded: true, recentProjects: [], foldedKinds: [] })
})

afterEach(() => vi.unstubAllGlobals())

// The session and version requests resolve slowly on a loaded CI runner.
const SLOW = { timeout: 15_000 }
const SLOW_FIND = { timeout: 5_000 }

const accountReady = () => screen.findByRole("button", { name: "Account" }, SLOW_FIND)

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="sidebar-test-path">{pathname}</div>
}

/** The provider as AppShell wires it: open state owned by the shell store. */
function ControlledSidebar() {
  const expanded = useShellStore((s) => s.desktopExpanded)
  return (
    <SidebarProvider
      open={expanded}
      onOpenChange={(v) => useShellStore.setState({ desktopExpanded: v })}
    >
      <Sidebar />
    </SidebarProvider>
  )
}

function renderSidebar(path = "/projects") {
  useTabStore.setState({ activeProjectId: path.match(/^\/projects\/([^/]+)/)?.[1] ?? null })
  const projects = projectRows.map((p) => ({ ...PROJECT, ...p }))
  http.route("/api/v1/projects/", {
    data: projects,
    meta: { ...LIST_META, limit: 100, count: projects.length, total: projects.length },
  })
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  const urlId = path.match(/^\/projects\/([^/]+)/)?.[1]
  for (const p of projects) routeProject(http, p)
  if (urlId && !projects.some((p) => p.id === urlId)) routeProject(http, { ...PROJECT, id: urlId })
  return renderApp(
    <>
      <ControlledSidebar />
      <Probe />
    </>,
    { route: path, stub: http },
  )
}

describe("Sidebar blocks", SLOW, () => {
  it("orders logo, switcher, Search, then footer Settings, Admin, account", async () => {
    renderSidebar("/projects/A")
    await accountReady()

    const logo = screen.getByRole("link", { name: "PyPSA App" })
    const switcher = screen.getByRole("button", { name: "Open a project" })
    const search = screen.getByRole("button", { name: "Search commands" })
    const settings = screen.getByRole("button", { name: "Settings" })
    const admin = screen.getByRole("link", { name: "Admin" })
    const account = screen.getByRole("button", { name: "Account" })

    const before = (a: Element, b: Element) =>
      (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
    expect(before(logo, switcher)).toBe(true)
    expect(before(switcher, search)).toBe(true)
    expect(before(search, settings)).toBe(true)
    expect(before(settings, admin)).toBe(true)
    expect(before(admin, account)).toBe(true)
  })

  it("keeps the footer order Settings, Admin, account, with no Runs link", async () => {
    renderSidebar("/projects/A")
    await accountReady()
    const footer = document.querySelector('[data-slot="sidebar-footer"]')!
    const names = [...footer.querySelectorAll("[aria-label]")].map((el) =>
      el.getAttribute("aria-label"),
    )
    expect(names).toEqual(["Settings", "Admin", "Account"])
  })

  it("has no flat Projects nav item", () => {
    renderSidebar()
    expect(screen.queryByRole("link", { name: "Projects" })).not.toBeInTheDocument()
  })

  it("has no Tasks control anywhere", () => {
    renderSidebar("/projects/A")
    expect(screen.queryByRole("button", { name: "Tasks" })).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Tasks" })).not.toBeInTheDocument()
    expect(screen.queryByText("Tasks")).not.toBeInTheDocument()
  })
})

describe("Sidebar Settings", SLOW, () => {
  it("opens the Settings dialog in place, a button never marked active", async () => {
    renderSidebar("/projects/A")
    const settings = screen.getByRole("button", { name: "Settings" })
    expect(screen.queryByRole("link", { name: "Settings" })).toBeNull()

    await userEvent.click(settings)
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: undefined })
    expect(screen.getByTestId("sidebar-test-path")).toHaveTextContent("/projects/A")
    expect(settings).not.toHaveAttribute("data-active")
  })
})

describe("Sidebar content", SLOW, () => {
  it("shows the explorer on a project route", () => {
    renderSidebar("/projects/A")
    expect(screen.getByText("Networks")).toBeInTheDocument()
  })

  it("renders nothing off a project route", () => {
    renderSidebar("/projects")
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
    expect(screen.queryByTitle("All projects")).not.toBeInTheDocument()
    expect(screen.queryByText("Recent projects")).not.toBeInTheDocument()
  })
})

describe("Sidebar toggle", SLOW, () => {
  it("drops the redundant footer collapse button, leaving the header trigger and rail", () => {
    renderSidebar()
    expect(screen.queryByRole("button", { name: /toggle sidebar/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /collapse/i })).not.toBeInTheDocument()
  })

  it("flips desktopExpanded on mod+B", () => {
    useShellStore.setState({ desktopExpanded: true })
    renderSidebar()
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true }))
    expect(useShellStore.getState().desktopExpanded).toBe(false)
  })

  it("opens the sheet, not the flag, on mod+B when mobile", async () => {
    mobile.value = true
    useShellStore.setState({ desktopExpanded: false })
    renderSidebar("/projects/A")
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true }))
    expect(await screen.findByRole("dialog", {}, SLOW_FIND)).toBeInTheDocument()
    expect(useShellStore.getState().desktopExpanded).toBe(false)
  })

  it("shows the expanded layout in the mobile sheet with desktopExpanded false", async () => {
    mobile.value = true
    useShellStore.setState({ desktopExpanded: false, recentProjects: ["A"] })
    projectRows = [{ id: "A", name: "Alpha" }]
    renderSidebar("/projects/A")
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true }))
    expect(await screen.findByText("Networks", {}, SLOW_FIND)).toBeInTheDocument()
  })
})

describe("Sidebar edge rail", SLOW, () => {
  // The rail only reaches the store through a controlled provider, as in AppShell.
  function renderControlled() {
    function Controlled() {
      const expanded = useShellStore((s) => s.desktopExpanded)
      return (
        <SidebarProvider
          open={expanded}
          onOpenChange={(v) => useShellStore.setState({ desktopExpanded: v })}
        >
          <Sidebar />
        </SidebarProvider>
      )
    }
    http.route("/api/v1/projects/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    return renderApp(<Controlled />, { route: "/projects", stub: http })
  }

  it("renders the rail and clicking it collapses the sidebar", async () => {
    useShellStore.setState({ desktopExpanded: true })
    renderControlled()
    const rail = screen.getByRole("button", { name: "Sidebar rail" })
    await userEvent.click(rail)
    expect(useShellStore.getState().desktopExpanded).toBe(false)
  })

  it("expands a collapsed sidebar on rail click", async () => {
    useShellStore.setState({ desktopExpanded: false })
    renderControlled()
    await userEvent.click(screen.getByRole("button", { name: "Sidebar rail" }))
    expect(useShellStore.getState().desktopExpanded).toBe(true)
  })
})

describe("Sidebar logo", SLOW, () => {
  const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

  const hoverLogo = async () => {
    await userEvent.hover(screen.getByRole("link", { name: "PyPSA App" }))
    await waitFor(() => expect(tooltip()).not.toBeNull(), SLOW_FIND)
    return tooltip()!
  }

  it("links to /projects", () => {
    renderSidebar()
    expect(screen.getByRole("link", { name: "PyPSA App" })).toHaveAttribute("href", "/projects")
  })

  it("shows the cached version in the tooltip before /version resolves", async () => {
    http.route("/api/v1/version/", () => new Promise(() => {}))
    http.route("/api/v1/auth/me", { detail: "Not authenticated" }, 401)
    localStorage.setItem(
      "pypsa-version-cache",
      JSON.stringify({ version: "1.2.3", pypsa_version: "0.30.0" }),
    )
    renderSidebar()
    expect(await hoverLogo()).toHaveTextContent("App 1.2.3 · PyPSA 0.30.0")
  })

  it("replaces the cached version with fresh data and recaches it", async () => {
    localStorage.setItem(
      "pypsa-version-cache",
      JSON.stringify({ version: "1.0.0", pypsa_version: "0.30" }),
    )
    routeSession({ version: "2.0.0", pypsa_version: "0.35" })
    renderSidebar()
    expect(await hoverLogo()).toHaveTextContent("App 2.0.0 · PyPSA 0.35")
    expect(JSON.parse(localStorage.getItem("pypsa-version-cache")!)).toMatchObject({
      version: "2.0.0",
      pypsa_version: "0.35",
    })
  })

  it("renders no v… badge text anywhere", async () => {
    routeSession({ version: "0.1.0a2.dev362+g1f07f5db.d20260821", pypsa_version: "0.35" })
    renderSidebar()
    await accountReady()
    expect(screen.queryByText(/^v\d/)).not.toBeInTheDocument()
  })
})

describe("Sidebar collapsed rail", SLOW, () => {
  it("carries logo, one project tile, Search, Settings, Account and the rail, no explorer", async () => {
    projectRows = [{ id: "A", name: "Alpha" }]
    useShellStore.setState({ desktopExpanded: false, recentProjects: ["A"] })
    renderSidebar("/projects/A")
    await accountReady()

    const present = (name: string | RegExp) =>
      screen.queryByRole("button", { name }) ?? screen.queryByRole("link", { name })
    for (const name of ["PyPSA App", /search/i, "Settings", "Account", "Sidebar rail"]) {
      expect(present(name)).toBeInTheDocument()
    }
    // The one project switcher tile, no separate name button.
    expect(screen.getAllByRole("button", { name: "Alpha" })).toHaveLength(1)
    expect(screen.queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
  })

  it("renders no body content when collapsed off a project", () => {
    useShellStore.setState({ desktopExpanded: false })
    renderSidebar("/projects")
    expect(screen.queryByTitle("All projects")).not.toBeInTheDocument()
  })
})

describe("Sidebar footer", SLOW, () => {
  it("has no Runs link on or off a project route", () => {
    const { unmount } = renderSidebar("/projects/A")
    expect(screen.queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
    unmount()
    renderSidebar("/projects")
    expect(screen.queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
  })

  it("shows Send feedback without a feedback inbox", async () => {
    routeSession({ feedback_inbox: false })
    renderSidebar("/projects")
    expect(
      await screen.findByRole("button", { name: "Send feedback" }, SLOW_FIND),
    ).toBeInTheDocument()
  })
})

describe("Sidebar gating", SLOW, () => {
  it("hides Admin unless the user may administer", async () => {
    routeSession({}, { ...ADMIN, role: "member" })
    renderSidebar()
    await accountReady()
    expect(screen.queryByRole("link", { name: "Admin" })).not.toBeInTheDocument()
  })

  it("shows Admin when the user may administer", async () => {
    renderSidebar()
    expect(await screen.findByRole("link", { name: "Admin" }, SLOW_FIND)).toBeInTheDocument()
  })
})
