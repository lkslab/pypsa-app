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
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { Sidebar } from "./Sidebar"
import { shortVersion } from "./version"

let authState = {
  mode: "single-user" as string,
  deploymentMode: "server" as "local" | "server",
  user: null as unknown,
  version: null as unknown,
  runsEnabled: true,
  canAdminister: true,
  isDark: false,
}

vi.mock("@/stores/auth", () => ({
  useAuth: () => authState,
  logout: () => {},
}))

let activeRunCount = { active: 0, failed: false }
let projectRows: { id: string; name: string; effective_role: string; is_personal?: boolean }[] = []

const { useActiveRunCount } = vi.hoisted(() => ({ useActiveRunCount: vi.fn() }))

vi.mock("@/lib/api/queries", () => ({
  useActiveRunCount,
  useProjects: () => ({
    data: {
      data: projectRows,
      meta: { total: projectRows.length, offset: 0, limit: 100, count: projectRows.length },
    },
  }),
  useProject: () => ({ data: undefined }),
  useProjectContents: () => ({ data: undefined }),
  useWorkdirDir: () => ({ data: undefined }),
  usePendingImports: () => [],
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
    isDark: false,
  }
  activeRunCount = { active: 0, failed: false }
  projectRows = []
  useActiveRunCount.mockReset()
  useActiveRunCount.mockImplementation(() => activeRunCount)
  localStorage.removeItem("pypsa-version-cache")
  useWorkspaceLayout.setState({ sidebar: true, currentProjectId: "", recentProjects: [], foldedCategories: [] })
})

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="sidebar-test-path">{pathname}</div>
}

function renderSidebar(path = "/projects") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={testQueryClient()}>
        <TooltipProvider>
          <SidebarProvider>
            <Sidebar />
          </SidebarProvider>
        </TooltipProvider>
        <Probe />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("Sidebar blocks", () => {
  it("orders logo, switcher, Search, then footer Runs, Settings, Admin, account", () => {
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    renderSidebar("/projects/A")

    const logo = screen.getByRole("link", { name: "PyPSA App" })
    const switcher = screen.getByRole("button", { name: "Open a project" })
    const search = screen.getByRole("button", { name: "Search commands" })
    const runs = screen.getByRole("link", { name: "Runs" })
    const settings = screen.getByRole("link", { name: "Settings" })
    const admin = screen.getByRole("link", { name: "Admin" })
    const account = screen.getByRole("button", { name: "Account" })

    const before = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
    expect(before(logo, switcher)).toBe(true)
    expect(before(switcher, search)).toBe(true)
    expect(before(search, runs)).toBe(true)
    expect(before(runs, settings)).toBe(true)
    expect(before(settings, admin)).toBe(true)
    expect(before(admin, account)).toBe(true)
  })

  it("keeps the footer order Runs, Settings, Admin, account", () => {
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    renderSidebar("/projects/A")
    const footer = document.querySelector('[data-slot="sidebar-footer"]')!
    const names = [...footer.querySelectorAll("[aria-label]")].map((el) => el.getAttribute("aria-label"))
    expect(names).toEqual(["Runs", "Settings", "Admin", "Account"])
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

describe("Sidebar content", () => {
  it("shows the explorer on a project route", () => {
    renderSidebar("/projects/A")
    expect(screen.getByText("Networks")).toBeInTheDocument()
  })

  it("renders nothing off a project route", () => {
    renderSidebar("/runs")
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

  it("flips the store on mod+B", () => {
    useWorkspaceLayout.setState({ sidebar: true })
    renderSidebar()
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, metaKey: true }))
    expect(useWorkspaceLayout.getState().sidebar).toBe(false)
  })
})

describe("Sidebar edge rail", () => {
  // The rail only reaches the store through a controlled provider, as in AppShell.
  function renderControlled() {
    function Controlled() {
      const expanded = useWorkspaceLayout((s) => s.sidebar)
      return (
        <SidebarProvider open={expanded} onOpenChange={(v) => useWorkspaceLayout.setState({ sidebar: v })}>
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
    useWorkspaceLayout.setState({ sidebar: true })
    renderControlled()
    const rail = screen.getByRole("button", { name: "Sidebar rail" })
    await userEvent.click(rail)
    expect(useWorkspaceLayout.getState().sidebar).toBe(false)
  })

  it("expands a collapsed sidebar on rail click", async () => {
    useWorkspaceLayout.setState({ sidebar: false })
    renderControlled()
    await userEvent.click(screen.getByRole("button", { name: "Sidebar rail" }))
    expect(useWorkspaceLayout.getState().sidebar).toBe(true)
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

describe("shortVersion", () => {
  it("drops the local and post segments and abbreviates the dev suffix", () => {
    expect(shortVersion("2026.9.0a0.post1.dev82+g9e061058e")).toBe("2026.9.0a0.d82")
  })

  it("abbreviates a bare dev suffix, two-digit month included", () => {
    expect(shortVersion("2026.12.0a0.dev123")).toBe("2026.12.0a0.d123")
  })

  it("leaves a release version unchanged", () => {
    expect(shortVersion("2026.9.0a0")).toBe("2026.9.0a0")
  })
})

describe("Sidebar collapsed rail", () => {
  it("carries logo, one project tile, Search, Runs with its badge, Settings, Account and the rail, no explorer", () => {
    activeRunCount = { active: 2, failed: false }
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    projectRows = [{ id: "A", name: "Alpha", effective_role: "owner", is_personal: false }]
    useWorkspaceLayout.setState({ sidebar: false, currentProjectId: "A", recentProjects: [] })
    renderSidebar("/projects/A")

    const present = (name: string | RegExp) =>
      screen.queryByRole("button", { name }) ?? screen.queryByRole("link", { name })
    for (const name of ["PyPSA App", /search/i, "Runs", "Settings", "Account", "Sidebar rail"]) {
      expect(present(name)).toBeInTheDocument()
    }
    // The one project switcher tile, no separate name button.
    expect(screen.getAllByRole("button", { name: "Alpha" })).toHaveLength(1)
    expect(screen.getByRole("status", { name: "2 active run(s)" })).toBeInTheDocument()
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
  })

  it("renders no body content when collapsed off a project", () => {
    useWorkspaceLayout.setState({ sidebar: false })
    renderSidebar("/runs")
    expect(screen.queryByTitle("All projects")).not.toBeInTheDocument()
  })
})

describe("Sidebar runs badge", () => {
  it("mentions the failed run in the badge's accessible name", () => {
    activeRunCount = { active: 2, failed: true }
    renderSidebar()
    expect(screen.getByRole("status", { name: "2 active run(s), latest run failed" })).toBeInTheDocument()
  })
})

describe("Sidebar Runs footer item", () => {
  it("scopes Runs to the project on a project route and queries that project's count", () => {
    renderSidebar("/projects/A")
    expect(screen.getByRole("link", { name: "Runs" })).toHaveAttribute("href", "/runs?project=A")
    expect(useActiveRunCount).toHaveBeenCalledWith({ enabled: true, projectId: "A" })
  })

  it("links to /runs off a project route", () => {
    renderSidebar("/settings")
    expect(screen.getByRole("link", { name: "Runs" })).toHaveAttribute("href", "/runs")
    expect(useActiveRunCount).toHaveBeenCalledWith({ enabled: true, projectId: undefined })
  })

  it("stays active on /runs?project=A", () => {
    renderSidebar("/runs?project=A")
    expect(screen.getByRole("link", { name: "Runs" })).toHaveAttribute("data-active")
  })
})

describe("Sidebar gating", () => {
  it("hides Runs when runs are disabled", () => {
    authState = { ...authState, runsEnabled: false }
    renderSidebar()
    expect(screen.queryByRole("link", { name: "Runs" })).not.toBeInTheDocument()
  })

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
