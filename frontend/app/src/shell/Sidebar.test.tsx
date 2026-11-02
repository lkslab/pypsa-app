/**
 * The app shell's expanding sidebar. Fixed blocks divide it, the header's
 * logo, separator and project switcher, then Search, the body's explorer
 * (nothing off a project route), and the footer ending in the account
 * profile. These tests pin the block order, the gating, the edge rail
 * toggle, and the collapsed rail a refactor could quietly break.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { testQueryClient } from "@/test/query-harness"
import { SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { useDialogStore } from "@/stores/dialogs"
import { useTabStore } from "@/workspace"
import { useShellStore } from "./store"
import { Sidebar } from "./Sidebar"

let authState = {
  mode: "single-user" as string,
  deploymentMode: "server" as "local" | "server",
  user: null as unknown,
  version: null as unknown,
  runsEnabled: true,
  canAdminister: true,
  canConfigureModels: true,
  isDark: false,
}

const mobile = vi.hoisted(() => ({ value: false }))

vi.mock("@/hooks/use-mobile", () => ({
  useIsMobile: () => mobile.value,
  isMobileViewport: () => mobile.value,
}))

vi.mock("@/stores/auth", () => ({
  useAuth: () => authState,
  logout: () => {},
}))

let projectRows: { id: string; name: string; effective_role: string }[] = []

vi.mock("@/lib/api/queries", () => ({
  useProjects: () => ({
    data: {
      data: projectRows,
      meta: { total: projectRows.length, offset: 0, limit: 100, count: projectRows.length },
    },
  }),
  useProject: () => ({ data: undefined }),
  useProjectContents: () => ({ data: undefined }),
  useProjectRuns: () => ({ data: undefined, isError: false, isSuccess: false }),
  useProjectNetworks: () => ({ data: undefined, isError: false }),
  useCreateProject: () => ({ mutateAsync: async () => ({}), isPending: false }),
  useUpdateAgentSession: () => ({ mutate: () => {} }),
  useDeleteAgentSession: () => ({ mutate: () => {} }),
  PROJECT_NAME_LOOKUP: {},
}))

beforeEach(() => {
  authState = {
    mode: "single-user",
    deploymentMode: "server",
    user: null,
    version: null,
    runsEnabled: true,
    canAdminister: true,
    canConfigureModels: true,
    isDark: false,
  }
  projectRows = []
  localStorage.removeItem("pypsa-version-cache")
  mobile.value = false
  useDialogStore.setState({ open: null })
  useShellStore.setState({ desktopExpanded: true, recentProjects: [], foldedKinds: [] })
})

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="sidebar-test-path">{pathname}</div>
}

/** The provider as AppShell wires it: open state owned by the shell store. */
function ControlledSidebar() {
  const expanded = useShellStore((s) => s.desktopExpanded)
  return (
    <SidebarProvider open={expanded} onOpenChange={(v) => useShellStore.setState({ desktopExpanded: v })}>
      <Sidebar />
    </SidebarProvider>
  )
}

function renderSidebar(path = "/projects") {
  useTabStore.setState({ activeProjectId: path.match(/^\/projects\/([^/]+)/)?.[1] ?? null })
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={testQueryClient()}>
        <TooltipProvider>
          <ControlledSidebar />
        </TooltipProvider>
        <Probe />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("Sidebar blocks", () => {
  it("orders logo, switcher, Search, then footer Settings, Admin, account", () => {
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    renderSidebar("/projects/A")

    const logo = screen.getByRole("link", { name: "PyPSA App" })
    const switcher = screen.getByRole("button", { name: "Open a project" })
    const search = screen.getByRole("button", { name: "Search commands" })
    const settings = screen.getByRole("button", { name: "Settings" })
    const admin = screen.getByRole("link", { name: "Admin" })
    const account = screen.getByRole("button", { name: "Account" })

    const before = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
    expect(before(logo, switcher)).toBe(true)
    expect(before(switcher, search)).toBe(true)
    expect(before(search, settings)).toBe(true)
    expect(before(settings, admin)).toBe(true)
    expect(before(admin, account)).toBe(true)
  })

  it("keeps the footer order Settings, Admin, account, with no Runs link", () => {
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    renderSidebar("/projects/A")
    const footer = document.querySelector('[data-slot="sidebar-footer"]')!
    const names = [...footer.querySelectorAll("[aria-label]")].map((el) => el.getAttribute("aria-label"))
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

describe("Sidebar Settings", () => {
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

describe("Sidebar content", () => {
  it("shows the explorer on a project route", () => {
    renderSidebar("/projects/A")
    expect(screen.getByText("Networks")).toBeInTheDocument()
  })

  it("renders nothing off a project route", () => {
    renderSidebar("/settings")
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
    expect(screen.queryByTitle("All projects")).not.toBeInTheDocument()
    expect(screen.queryByText("Recent projects")).not.toBeInTheDocument()
  })
})

describe("Sidebar toggle", () => {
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
    expect(await screen.findByRole("dialog")).toBeInTheDocument()
    expect(useShellStore.getState().desktopExpanded).toBe(false)
  })

  it("shows the expanded layout in the mobile sheet with desktopExpanded false", async () => {
    mobile.value = true
    useShellStore.setState({ desktopExpanded: false, recentProjects: ["A"] })
    projectRows = [{ id: "A", name: "Alpha", effective_role: "owner" }]
    renderSidebar("/projects/A")
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true }))
    expect(await screen.findByText("Networks")).toBeInTheDocument()
  })
})

describe("Sidebar edge rail", () => {
  // The rail only reaches the store through a controlled provider, as in AppShell.
  function renderControlled() {
    function Controlled() {
      const expanded = useShellStore((s) => s.desktopExpanded)
      return (
        <SidebarProvider open={expanded} onOpenChange={(v) => useShellStore.setState({ desktopExpanded: v })}>
          <Sidebar />
        </SidebarProvider>
      )
    }
    return render(
      <MemoryRouter initialEntries={["/projects"]}>
        <QueryClientProvider client={testQueryClient()}>
          <Controlled />
        </QueryClientProvider>
      </MemoryRouter>,
    )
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

describe("Sidebar logo", () => {
  const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

  const hoverLogo = async () => {
    await userEvent.hover(screen.getByRole("link", { name: "PyPSA App" }))
    await waitFor(() => expect(tooltip()).not.toBeNull())
    return tooltip()!
  }

  it("links to /projects", () => {
    renderSidebar()
    expect(screen.getByRole("link", { name: "PyPSA App" })).toHaveAttribute("href", "/projects")
  })

  it("shows the cached version in the tooltip before /version resolves", async () => {
    localStorage.setItem("pypsa-version-cache", JSON.stringify({ version: "1.2.3", pypsa_version: "0.30.0" }))
    renderSidebar()
    expect(await hoverLogo()).toHaveTextContent("App 1.2.3 · PyPSA 0.30.0")
  })

  it("replaces the cached version with fresh data and recaches it", async () => {
    localStorage.setItem("pypsa-version-cache", JSON.stringify({ version: "1.0.0", pypsa_version: "0.30" }))
    authState = { ...authState, version: { version: "2.0.0", pypsa_version: "0.35" } }
    renderSidebar()
    expect(await hoverLogo()).toHaveTextContent("App 2.0.0 · PyPSA 0.35")
    expect(JSON.parse(localStorage.getItem("pypsa-version-cache")!)).toMatchObject({
      version: "2.0.0",
      pypsa_version: "0.35",
    })
  })

  it("renders no v… badge text anywhere", () => {
    authState = { ...authState, version: { version: "0.1.0a2.dev362+g1f07f5db.d20260821", pypsa_version: "0.35" } }
    renderSidebar()
    expect(screen.queryByText(/^v\d/)).not.toBeInTheDocument()
  })
})

describe("Sidebar collapsed rail", () => {
  it("carries logo, one project tile, Search, Settings, Account and the rail, no explorer", () => {
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    projectRows = [{ id: "A", name: "Alpha", effective_role: "owner" }]
    useShellStore.setState({ desktopExpanded: false, recentProjects: ["A"] })
    renderSidebar("/projects/A")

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
    renderSidebar("/settings")
    expect(screen.queryByTitle("All projects")).not.toBeInTheDocument()
  })
})

describe("Sidebar footer", () => {
  it("has no Runs link on or off a project route", () => {
    const { unmount } = renderSidebar("/projects/A")
    expect(screen.queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
    unmount()
    renderSidebar("/settings")
    expect(screen.queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
  })

  it("shows Send feedback in local mode", () => {
    authState = { ...authState, deploymentMode: "local" }
    renderSidebar("/settings")
    expect(screen.getByRole("button", { name: "Send feedback" })).toBeInTheDocument()
  })
})

describe("Sidebar gating", () => {
  it("hides Admin unless the user may administer", () => {
    authState = { ...authState, canAdminister: false }
    renderSidebar()
    expect(screen.queryByRole("link", { name: "Admin" })).not.toBeInTheDocument()
  })

  it("shows Admin when the user may administer", () => {
    authState = { ...authState, canAdminister: true }
    renderSidebar()
    expect(screen.getByRole("link", { name: "Admin" })).toBeInTheDocument()
  })
})
