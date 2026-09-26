/**
 * The project switcher: on a project route, one name-carrying "Switch
 * project" trigger; off one, a single "Open a project" trigger. Either opens
 * a menu of recents, all projects and a new one. These tests pin the
 * trigger's states, the menu's marking and dropped-id behavior, navigation,
 * new-project creation and the collapsed tile.
 */
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { useDialogStore } from "@/stores/dialogs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ProjectSwitcher } from "./ProjectSwitcher"

const PROJECTS = "/api/v1/projects/"

const projectList = (...entries: [id: string, name: string, isPersonal?: boolean][]) => ({
  data: entries.map(([id, name, isPersonal]) => ({
    id,
    name,
    effective_role: "owner" as const,
    instance_visible: false,
    is_personal: isPersonal ?? false,
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })),
  meta: { total: entries.length, offset: 0, limit: 100, count: entries.length },
})

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  useWorkspaceLayout.setState({ currentProjectId: "", recentProjects: [] })
  useDialogStore.setState({ open: null })
  fetchStub.route(PROJECTS, projectList(["A", "Alpha"], ["B", "Beta"], ["C", "Gamma"]))
})

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="path">{pathname}</div>
}

function renderSwitcher(expanded = true, initialPath = "/projects/A") {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <QueryClientProvider client={testQueryClient()}>
        <TooltipProvider>
          <SidebarProvider>
            <ProjectSwitcher expanded={expanded} />
          </SidebarProvider>
        </TooltipProvider>
        <Probe />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

const path = () => screen.getByTestId("path").textContent

describe("ProjectSwitcher on a project route", () => {
  it("renders nothing, including no separator, while the project lookup is pending", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    expect(screen.queryByText("/")).not.toBeInTheDocument()

    expect(await screen.findByRole("button", { name: "Switch project" })).toBeInTheDocument()
    expect(screen.getByText("/")).toBeInTheDocument()
  })

  it("reads the project's name on the trigger", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    expect(await screen.findByRole("button", { name: "Switch project" })).toHaveTextContent("Alpha")
  })

  it("opens the menu when the project name is clicked, without navigating", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    await userEvent.click(await screen.findByText("Alpha"))
    expect(await screen.findByRole("menuitem", { name: "All projects" })).toBeInTheDocument()
    expect(path()).toBe("/projects/A")
  })

  it("opens the menu from the Switch project trigger, marking the URL project", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    const alpha = await screen.findByRole("menuitem", { name: "Alpha" })
    const beta = screen.getByRole("menuitem", { name: "Beta" })
    expect(alpha).toHaveAttribute("aria-current", "true")
    expect(beta).not.toHaveAttribute("aria-current")
  })

  it("navigates when a recent row is clicked", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Beta" }))
    expect(path()).toBe("/projects/B")
  })

  it("drops ids the lookup no longer returns from the menu", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "Z", recentProjects: ["A", "Y"] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    await screen.findByRole("menuitem", { name: "Alpha" })
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Alpha",
      "Project settings…",
      "All projects",
      "New project",
    ])
  })

  it("offers Project settings for the URL project, opening the edit dialog on its own default tab", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Project settings…" }))

    // No tab forced: EditProjectTabs picks General for an owner, Members
    // otherwise, so a non-owner never lands on a fully disabled General form.
    expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "A" })
  })

  it("marks the personal project's row with a Personal badge", async () => {
    fetchStub.route(PROJECTS, projectList(["A", "Alpha", true], ["B", "Beta"]))
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    const alpha = await screen.findByRole("menuitem", { name: /Alpha/ })
    expect(within(alpha).getByText("Personal")).toBeInTheDocument()
    const beta = screen.getByRole("menuitem", { name: "Beta" })
    expect(within(beta).queryByText("Personal")).not.toBeInTheDocument()
  })

  it("navigates to all projects", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "All projects" }))
    expect(path()).toBe("/projects")
  })
})

describe("ProjectSwitcher off a project route", () => {
  it("invites opening a project on the trigger, still offering all projects and new project", async () => {
    renderSwitcher(true, "/settings")

    const trigger = await screen.findByRole("button", { name: "Open a project" })
    await userEvent.click(trigger)
    expect(await screen.findByRole("menuitem", { name: "All projects" })).toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: /new project/i })).toBeInTheDocument()
  })
})

describe("ProjectSwitcher new project", () => {
  const NEW_ID = "44444444-4444-4444-4444-444444444444"

  it("creates an Untitled project and navigates to it", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: [] })
    renderSwitcher()

    await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
    fetchStub.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner",
      instance_visible: false,
      is_personal: false,
      via_admin: false,
      path_missing: false,
      name_is_default: false,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    await userEvent.click(await screen.findByRole("menuitem", { name: /new project/i }))

    await screen.findByText(`/projects/${NEW_ID}`)
    const post = fetchStub.requests.find((r) => r.method === "POST" && r.path === PROJECTS)
    expect(post?.body).toEqual({ name: "Untitled project 1" })
    expect(useDialogStore.getState().open).toEqual({
      kind: "edit-project",
      projectId: NEW_ID,
      tab: "general",
    })
  })
})

describe("ProjectSwitcher collapsed", () => {
  it("shows exactly one tile with the project's initials, and clicking opens the menu", async () => {
    useWorkspaceLayout.setState({ currentProjectId: "A", recentProjects: ["B"] })
    renderSwitcher(false)

    await screen.findByText("AL")
    expect(screen.getAllByText("AL")).toHaveLength(1)

    await userEvent.click(screen.getByRole("button", { name: "Alpha" }))
    expect(await screen.findByRole("menuitem", { name: "All projects" })).toBeInTheDocument()
  })

  it("shows the dashed tile off a project route", async () => {
    renderSwitcher(false, "/settings")

    const trigger = await screen.findByRole("button", { name: "Open a project" })
    expect(within(trigger).queryByText("AL")).not.toBeInTheDocument()
  })
})
