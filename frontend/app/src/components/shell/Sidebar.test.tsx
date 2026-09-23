/**
 * The app shell's expanding sidebar. Fixed blocks divide it, brand and search,
 * All runs, the project switcher, the explorer, and the footer ending in the
 * account profile. These tests pin the block order, the gating, the edge rail
 * toggle, and the labeled Tasks row a refactor could quietly break.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { testQueryClient } from "@/test/query-harness"
import { SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { useShellStore } from "@/stores/shell"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { Sidebar } from "./Sidebar"
import { shortVersion } from "./version"

let authState = {
  mode: "single-user" as string,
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
let taskItems: { state: string }[] = []

vi.mock("@/lib/api/queries", () => ({
  useActiveRunCount: () => activeRunCount,
  useProjects: () => ({ data: { data: [], meta: { total: 0, offset: 0, limit: 100, count: 0 } } }),
  useProject: () => ({ data: undefined }),
  useProjectContents: () => ({ data: undefined }),
  useWorkdirDir: () => ({ data: undefined }),
  useCreateProject: () => ({ mutateAsync: async () => ({}), isPending: false }),
  useUpdateAgentSession: () => ({ mutate: () => {} }),
  useDeleteAgentSession: () => ({ mutate: () => {} }),
  useTasks: () => ({
    data: { data: taskItems, meta: { count: taskItems.length, limit: 50, offset: 0, total: taskItems.length } },
  }),
  isRunningTaskState: (s: string) => s === "PENDING" || s === "PROGRESS",
  PROJECT_NAME_LOOKUP: {},
}))

// The Tasks popover lazy-loads its heavy body. A stub keeps opening it cheap.
vi.mock("@/features/tasks/TasksTool", () => ({
  default: () => <div>tasks tool</div>,
}))

beforeEach(() => {
  authState = { mode: "single-user", user: null, version: null, runsEnabled: true, canAdminister: true, isDark: false }
  activeRunCount = { active: 0, failed: false }
  taskItems = []
  localStorage.removeItem("pypsa-version-cache")
  useShellStore.setState({ tasksOpen: false })
  useWorkspaceLayout.setState({ sidebar: true, currentProjectId: "", recentProjects: [], foldedCategories: [] })
})

function renderSidebar(path = "/projects") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={testQueryClient()}>
        <TooltipProvider>
          <SidebarProvider>
            <Sidebar />
          </SidebarProvider>
        </TooltipProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("Sidebar blocks", () => {
  it("orders the brand, All runs, then footer links, ending in the account profile", () => {
    renderSidebar()
    const links = screen.getAllByRole("link").map((l) => l.getAttribute("aria-label"))
    // Brand, then All runs, then footer, in document order.
    expect(links).toEqual(["PyPSA App", "All runs", "Settings", "Admin"])
  })

  it("renders All runs above the project switcher", () => {
    renderSidebar()
    const allRuns = screen.getByRole("link", { name: "All runs" })
    const switcher = screen.getByRole("button", { name: "Open a project" })
    expect(allRuns.compareDocumentPosition(switcher) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it("keeps the footer order Tasks, Settings, Admin, account", () => {
    authState = {
      ...authState,
      mode: "authenticated",
      user: { username: "ada", email: "ada@example.com", avatar_url: null },
    }
    renderSidebar()
    const footer = document.querySelector('[data-slot="sidebar-footer"]')!
    const names = [...footer.querySelectorAll("[aria-label]")].map((el) => el.getAttribute("aria-label"))
    expect(names).toEqual(["Tasks", "Settings", "Admin", "Account"])
  })

  it("has no flat Projects nav item", () => {
    renderSidebar()
    expect(screen.queryByRole("link", { name: "Projects" })).not.toBeInTheDocument()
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

describe("Sidebar tasks row", () => {
  it("shows the label and count badge when expanded", () => {
    taskItems = [{ state: "PROGRESS" }, { state: "PROGRESS" }, { state: "PROGRESS" }]
    useWorkspaceLayout.setState({ sidebar: true })
    renderSidebar()
    const tasks = screen.getByRole("button", { name: "Tasks" })
    expect(tasks).toHaveTextContent("Tasks")
    expect(tasks).toHaveTextContent("3")
  })

  it("is icon-only but still opens the popover when collapsed", async () => {
    useWorkspaceLayout.setState({ sidebar: false })
    renderSidebar()
    const tasks = screen.getByRole("button", { name: "Tasks" })
    expect(tasks).not.toHaveTextContent("Tasks")
    await userEvent.click(tasks)
    expect(useShellStore.getState().tasksOpen).toBe(true)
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

describe("Sidebar version badge", () => {
  it("paints the cached version before /version resolves", () => {
    localStorage.setItem("pypsa-version-cache", JSON.stringify({ version: "1.0.0", pypsa_version: "0.30" }))
    renderSidebar()
    expect(screen.getByText("v1.0.0")).toBeInTheDocument()
  })

  it("replaces the cached version once fresh data arrives and recaches it", () => {
    localStorage.setItem("pypsa-version-cache", JSON.stringify({ version: "1.0.0", pypsa_version: "0.30" }))
    authState = { ...authState, version: { version: "2.0.0", pypsa_version: "0.35" } }
    renderSidebar()
    expect(screen.getByText("v2.0.0")).toBeInTheDocument()
    expect(screen.queryByText("v1.0.0")).not.toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem("pypsa-version-cache")!)).toMatchObject({
      version: "2.0.0",
      pypsa_version: "0.35",
    })
  })

  it("renders no badge without fresh data or a cache", () => {
    authState = { ...authState, version: null }
    renderSidebar()
    expect(screen.queryByText(/^v\d/)).not.toBeInTheDocument()
  })

  it("trims the local segment, keeping the release and an abbreviated dev count", () => {
    authState = { ...authState, version: { version: "0.1.0a2.dev362+g1f07f5db.d20260821", pypsa_version: "0.35" } }
    renderSidebar()
    expect(screen.getByText("v0.1.0a2.d362")).toBeInTheDocument()
    expect(screen.queryByText(/g1f07f5db/)).not.toBeInTheDocument()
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
  it("carries brand, search, All runs (with badge), one switcher tile, tasks, settings, account and the rail, no Networks", () => {
    activeRunCount = { active: 2, failed: false }
    useWorkspaceLayout.setState({ sidebar: false })
    renderSidebar()
    const present = (name: string | RegExp) =>
      screen.queryByRole("button", { name }) ?? screen.queryByRole("link", { name })
    for (const name of ["PyPSA App", /search/i, "All runs", "Tasks", "Settings", "Sidebar rail"]) {
      expect(present(name)).toBeInTheDocument()
    }
    // The one project switcher tile, off a project route.
    expect(screen.getAllByRole("button", { name: "Open a project" })).toHaveLength(1)
    expect(screen.getByRole("status", { name: "2 active run(s)" })).toBeInTheDocument()
    expect(present("Networks")).not.toBeInTheDocument()
  })
})

describe("Sidebar runs badge", () => {
  it("mentions the failed run in the badge's accessible name", () => {
    activeRunCount = { active: 2, failed: true }
    renderSidebar()
    expect(screen.getByRole("status", { name: "2 active run(s), latest run failed" })).toBeInTheDocument()
  })
})

describe("Sidebar gating", () => {
  it("hides All runs when runs are disabled", () => {
    authState = { ...authState, runsEnabled: false }
    renderSidebar()
    expect(screen.queryByRole("link", { name: "All runs" })).not.toBeInTheDocument()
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
