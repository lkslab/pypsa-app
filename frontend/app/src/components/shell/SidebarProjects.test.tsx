/**
 * The sidebar's projects body. The project whose tree shows is the one in the
 * URL, and only on its route. Everywhere else the sidebar is recent rows plus
 * the all-projects link. Tree categories fold shut globally. These tests pin the
 * URL gating, category folding, recent rows, run rows, navigation and the
 * collapsed tile rail.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import type { components } from "@/lib/api/schema"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { SidebarProjects } from "./SidebarProjects"

const PROJECTS = "/api/v1/projects/"

const projectList = (...names: [string, string][]) => ({
  data: names.map(([id, name]) => ({
    id,
    name,
    effective_role: "owner" as const,
    instance_visible: false,
    is_personal: false,
    via_admin: false,
    path_missing: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })),
  meta: { total: names.length, offset: 0, limit: 100, count: names.length },
})

const projectListWithRole = (id: string, name: string, effective_role: "owner" | "editor" | "viewer") => ({
  data: [
    {
      id,
      name,
      effective_role,
      instance_visible: false,
      is_personal: false,
      via_admin: false,
      path_missing: false,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    },
  ],
  meta: { total: 1, offset: 0, limit: 100, count: 1 },
})

type ProjectContents = components["schemas"]["ProjectContentsResponse"]

const contents = (over: Partial<ProjectContents> = {}): ProjectContents => ({
  networks: [],
  runs: [],
  reports: [],
  sessions: [],
  ...over,
})

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useWorkspaceLayout.setState({ currentProjectId: "", recentProjects: [], foldedCategories: [] })
  fetchStub.route(PROJECTS, projectList(["A", "Alpha"], ["B", "Beta"], ["C", "Gamma"]))
})

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="path">{pathname}</div>
}

const path = () => screen.getByTestId("path").textContent

function renderProjects(urlId = "A", expanded = true, initialPath?: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath ?? `/projects/${urlId}`]}>
      <QueryClientProvider client={testQueryClient()}>
        <SidebarProjects expanded={expanded} />
        <Probe />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const projectLinks = () =>
  screen.getAllByRole("link").filter((l) => l.getAttribute("href")?.startsWith("/projects/"))

describe("SidebarProjects expanded", () => {
  it("shows the current project's tree and a recent project as a bare row", async () => {
    fetchStub.route(
      "/api/v1/projects/A/contents",
      contents({ networks: [{ id: "n1", name: "Base case" }], reports: [{ id: "r1", name: "Summary" }] }),
    )
    fetchStub.route("/api/v1/projects/B/contents", contents({ networks: [{ id: "n2", name: "Should hide" }] }))
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderProjects("A")

    await screen.findByRole("link", { name: /Alpha/ })
    expect(screen.getByRole("link", { name: /Beta/ })).toBeInTheDocument()
    expect(await screen.findByText("Base case")).toBeInTheDocument()
    expect(screen.getByText("Summary")).toBeInTheDocument()
    // The recent project's contents never render.
    expect(screen.queryByText("Should hide")).not.toBeInTheDocument()
    // aria-current is the only current-project signal a screen reader gets.
    expect(screen.getByRole("link", { name: /Alpha/ })).toHaveAttribute("aria-current", "page")
  })

  it("hides empty groups and never shows placeholders", async () => {
    fetchStub.route("/api/v1/projects/A/contents", contents({ networks: [{ id: "n1", name: "Base case" }] }))
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await screen.findByText("Base case")
    expect(screen.getByText("Networks")).toBeInTheDocument()
    expect(screen.queryByText("Reports")).not.toBeInTheDocument()
    expect(screen.queryByText("Runs")).not.toBeInTheDocument()
  })

  it("shows No items yet for a current project with empty contents", async () => {
    fetchStub.route("/api/v1/projects/A/contents", contents())
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await screen.findByRole("link", { name: /Alpha/ })
    expect(await screen.findByText(/no items yet/i)).toBeInTheDocument()
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
  })

  it("renders nothing when there is no current project and no recents", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "", recentProjects: [] })
    renderProjects("", true, "/networks")

    await screen.findByTestId("path")
    expect(screen.queryByText("Projects")).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: /all projects/i })).not.toBeInTheDocument()
  })

  it("folds a category to a count and unfolds it back, without navigating", async () => {
    fetchStub.route(
      "/api/v1/projects/A/contents",
      contents({ networks: [{ id: "n1", name: "Base case" }, { id: "n2", name: "High wind" }] }),
    )
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await screen.findByText("Base case")
    await userEvent.click(screen.getByRole("button", { name: /networks/i }))
    expect(useWorkspaceLayout.getState().foldedCategories).toEqual(["Networks"])
    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(screen.getByText("2")).toBeInTheDocument()
    expect(path()).toBe("/projects/A")

    await userEvent.click(screen.getByRole("button", { name: /networks/i }))
    expect(screen.getByText("Base case")).toBeInTheDocument()
  })

  it("renders recents under a Recent label as muted rows", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderProjects("A")

    expect(await screen.findByText("Recent")).toBeInTheDocument()
    const beta = screen.getByRole("link", { name: "Beta" })
    expect(beta.className).toContain("text-muted-foreground")
  })

  it("navigates when a recent row is clicked", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderProjects("A")

    await userEvent.click(await screen.findByRole("link", { name: "Beta" }))
    expect(path()).toBe("/projects/B")
  })

  it("links out to all projects", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    expect(await screen.findByRole("link", { name: /all projects/i })).toHaveAttribute("href", "/projects")
  })

  it("demotes the last visited project to a recent row off a project URL", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A", true, "/runs/j1")

    const alpha = await screen.findByRole("link", { name: /Alpha/ })
    // Off the project URL there is no current project, only a muted recent row.
    expect(alpha).not.toHaveAttribute("aria-current", "page")
    expect(alpha.className).toContain("text-muted-foreground")
    expect(screen.getByText("Recent")).toBeInTheDocument()
    // And no tree, so a non-project URL never fetches a project's contents.
    expect(fetchStub.requests.some((r) => r.path.includes("/contents"))).toBe(false)
  })

  it("shows only recent rows and the all-projects link on the projects list", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderProjects("", true, "/projects")

    // The persisted current project is just the freshest recent here.
    const alpha = await screen.findByRole("link", { name: /Alpha/ })
    expect(alpha.className).toContain("text-muted-foreground")
    expect(screen.getByRole("link", { name: /Beta/ })).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /all projects/i })).toBeInTheDocument()
    expect(screen.queryByText("Networks")).not.toBeInTheDocument()
    expect(fetchStub.requests.some((r) => r.path.includes("/contents"))).toBe(false)
  })

  it("has no close button or context menu", async () => {
    fetchStub.route("/api/v1/projects/A/contents", contents())
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderProjects("A")

    await screen.findByRole("link", { name: /Alpha/ })
    expect(screen.queryByRole("button", { name: /close project/i })).not.toBeInTheDocument()
  })

  it("drops current and recent ids the query no longer returns", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "Z", recentProjects: ["A", "Y"] })
    renderProjects("A")

    await screen.findByRole("link", { name: /Alpha/ })
    // Z and Y are gone, only A survives, as the URL project.
    expect(projectLinks().map((l) => l.getAttribute("href"))).toEqual(["/projects/A"])
  })
})

describe("SidebarProjects collapsed", () => {
  it("renders the URL project first then recents, marking only the URL project", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B", "C"] })
    renderProjects("A", false)

    const alpha = await screen.findByRole("link", { name: "Alpha" })
    expect(alpha).toHaveTextContent("AL")
    expect(alpha).toHaveAttribute("aria-current", "page")
    expect(alpha.className).toContain("bg-accent")
    for (const name of ["Beta", "Gamma"]) {
      const tile = screen.getByRole("link", { name })
      expect(tile).not.toHaveAttribute("aria-current")
      expect(tile.className).not.toContain("bg-accent")
    }
    // No all-projects escape hatch in the collapsed rail.
    expect(screen.queryByRole("link", { name: /all projects/i })).not.toBeInTheDocument()
  })

  it("marks no tile off a project route", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderProjects("", false, "/runs/j1")

    const alpha = await screen.findByRole("link", { name: "Alpha" })
    expect(alpha).not.toHaveAttribute("aria-current")
    expect(alpha.className).not.toContain("bg-accent")
  })

  it("renders no tiles when nothing resolves", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "", recentProjects: [] })
    renderProjects("", false, "/networks")

    await screen.findByTestId("path")
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })
})

describe("SidebarProjects tree rows", () => {
  it("opens a network row as a tab in its project", async () => {
    fetchStub.route("/api/v1/projects/A/contents", contents({ networks: [{ id: "n1", name: "Base case" }] }))
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await userEvent.click(await screen.findByText("Base case"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(useTabStore.getState().projects.A.groups[0].activeKey).toBe("network:n1")
  })

  it("marks the row of the tab on screen and no other", async () => {
    fetchStub.route(
      "/api/v1/projects/A/contents",
      contents({
        networks: [
          { id: "n1", name: "Base case" },
          { id: "n2", name: "High wind" },
        ],
      }),
    )
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await userEvent.click(await screen.findByText("Base case"))

    const marked = screen.getAllByRole("button", { current: true })
    expect(marked).toHaveLength(1)
    expect(marked[0]).toHaveTextContent("Base case")
  })

  it("labels a run by its config file and opens it as a tab, marking the row active", async () => {
    fetchStub.route(
      "/api/v1/projects/A/contents",
      contents({
        runs: [
          {
            id: "j1",
            workflow: "https://github.com/PyPSA/pypsa-eur",
            configfile: "config/test/config.validator.yaml",
            status: "RUNNING",
          },
        ],
      }),
    )
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await userEvent.click(await screen.findByText("config.validator.yaml"))

    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["run:j1"])
    expect(useTabStore.getState().projects.A.groups[0].activeKey).toBe("run:j1")
  })

  it("falls back to the repo name when a run has no config file", async () => {
    fetchStub.route(
      "/api/v1/projects/A/contents",
      contents({
        runs: [{ id: "j1", workflow: "https://github.com/PyPSA/pypsa-eur", configfile: null, status: "COMPLETED" }],
      }),
    )
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
  })

  it("shows the Files category with the root entry count when the workdir has entries", async () => {
    fetchStub.route("/api/v1/projects/A/contents", contents({ networks: [{ id: "n1", name: "Base case" }] }))
    fetchStub.route("/api/v1/projects/A/workdir", {
      path: "",
      entries: [
        { name: "results", path: "results", kind: "dir", size: null },
        { name: "config.yaml", path: "config.yaml", kind: "file", size: 10 },
      ],
    })
    useWorkspaceLayout.setState({ foldedCategories: ["Files"] })
    renderProjects("A")

    // Folded, the category shows the number of root entries.
    const files = await screen.findByRole("button", { name: /files/i })
    expect(files).toHaveTextContent("2")
  })

  it("hides Promote from a viewer of the current project", async () => {
    fetchStub.route("/api/v1/projects/", projectListWithRole("A", "Alpha", "viewer"))
    fetchStub.route("/api/v1/projects/A/contents", contents())
    fetchStub.route("/api/v1/projects/A/workdir", {
      path: "",
      entries: [{ name: "base.nc", path: "base.nc", kind: "file", size: 2048 }],
    })
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await userEvent.click(await screen.findByRole("button", { name: /actions for base\.nc/i }))
    expect(await screen.findByRole("menu")).toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /promote to network/i })).not.toBeInTheDocument()
  })

  it("offers Promote to an editor of the current project", async () => {
    fetchStub.route("/api/v1/projects/", projectListWithRole("A", "Alpha", "editor"))
    fetchStub.route("/api/v1/projects/A/contents", contents())
    fetchStub.route("/api/v1/projects/A/workdir", {
      path: "",
      entries: [{ name: "base.nc", path: "base.nc", kind: "file", size: 2048 }],
    })
    useWorkspaceLayout.setState({ currentProjectId: "A" })
    renderProjects("A")

    await userEvent.click(await screen.findByRole("button", { name: /actions for base\.nc/i }))
    expect(await screen.findByRole("menuitem", { name: /promote to network/i })).toBeInTheDocument()
  })
})
