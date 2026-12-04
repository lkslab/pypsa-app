/**
 * The shell header breadcrumbs. The root crumb derives from the pathname and
 * the active project's name is the one trailing crumb.
 */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import {
  LIST_META,
  PROJECT as BASE_PROJECT,
  renderApp,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useTabStore } from "@/workspace/store"
import { useShellStore } from "./store"
import { AppShell, ShellBreadcrumbs } from "./AppShell"

beforeEach(() => {
  useTabStore.setState({ activeProjectId: null })
  useShellStore.setState(useShellStore.getInitialState())
})

const PROJECT = { ...BASE_PROJECT, id: "A", name: "Acme" }

function renderCrumbs(path: string, stub = stubFetch()) {
  return renderApp(<ShellBreadcrumbs />, { route: path, stub })
}

describe("ShellBreadcrumbs", () => {
  it("renders the root crumb from the first pathname segment", () => {
    renderCrumbs("/projects/p1")
    const root = screen.getByRole("link", { name: "Projects" })
    expect(root).toHaveAttribute("href", "/projects")
  })

  it("falls back to Home for unknown sections", () => {
    renderCrumbs("/whatever")
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("href", "/")
  })

  it("renders no breadcrumb root for the withdrawn /reports route", () => {
    renderCrumbs("/reports")
    expect(screen.queryByRole("link", { name: "Reports" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("href", "/")
  })

  it("renders no breadcrumb root for the withdrawn /workspace route", () => {
    renderCrumbs("/workspace")
    expect(screen.queryByRole("link", { name: "Workspace" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("href", "/")
  })

  it("shows the project name as the current page once it resolves, absent before", async () => {
    useTabStore.setState({ activeProjectId: "A" })
    const http = stubFetch()
    http.route("/api/v1/projects/A", PROJECT)
    renderCrumbs("/projects/A", http)
    expect(screen.queryByText("Acme")).not.toBeInTheDocument()
    const page = await screen.findByText("Acme")
    expect(page).toHaveAttribute("aria-current", "page")
    expect(page.closest("a")).toBeNull()
  })

  it("lets the nav and list shrink below their content width", () => {
    renderCrumbs("/projects/p1")
    const nav = screen.getByRole("navigation", { name: "breadcrumb" })
    expect(nav.className).toContain("min-w-0")
    expect(nav.className).toContain("flex-1")
    const list = nav.querySelector("ol")
    expect(list?.className).toContain("min-w-0")
  })

  it("lets the project crumb shrink and truncate while the root keeps its width", async () => {
    useTabStore.setState({ activeProjectId: "A" })
    const http = stubFetch()
    http.route("/api/v1/projects/A", {
      ...PROJECT,
      name: "A very long project name that would overflow",
    })
    renderCrumbs("/projects/A", http)
    const item = (await screen.findByText(/very long project name/)).closest("li")
    expect(item?.className).toContain("min-w-0")
    expect(item?.className).not.toContain("grow")
    expect(screen.getByRole("link", { name: "Projects" }).closest("li")?.className).toContain(
      "shrink-0",
    )
  })
})

describe("AppShell chat toggle", () => {
  const renderShell = () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", {
      data: [BASE_PROJECT],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, BASE_PROJECT)
    return renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/projects/:projectId/*" element={null} />
        </Route>
      </Routes>,
      { route: "/projects/p1", stub },
    )
  }

  it("shows no chat toggle on a project route whose workspace never mounted (404)", () => {
    useTabStore.setState({ activeProjectId: null })
    renderShell()
    expect(screen.queryByRole("button", { name: /chat/i })).not.toBeInTheDocument()
  })

  it("mounts the command palette inside the shell", async () => {
    renderShell()
    await userEvent.keyboard("{Control>}k{/Control}")
    expect(await screen.findByPlaceholderText(/search commands/i)).toBeInTheDocument()
  })

  it('names the sidebar trigger "Toggle sidebar"', () => {
    renderShell()
    expect(screen.getByRole("button", { name: "Toggle sidebar" })).toBeInTheDocument()
  })

  it("drives the sidebar from desktopExpanded", () => {
    useShellStore.setState({ desktopExpanded: false })
    renderShell()
    expect(document.querySelector('[data-slot="sidebar"]')).toHaveAttribute(
      "data-state",
      "collapsed",
    )
  })

  it("renders the header row with breadcrumbs outside a workspace", () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", {
      data: [BASE_PROJECT],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="networks" element={null} />
        </Route>
      </Routes>,
      { route: "/networks", stub },
    )
    expect(screen.getByRole("navigation", { name: "breadcrumb" })).toBeInTheDocument()
  })

  it("renders no header row on a desktop workspace", () => {
    useTabStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(screen.queryByRole("navigation", { name: "breadcrumb" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /chat/i })).not.toBeInTheDocument()
  })

  describe("on mobile", () => {
    const width = window.innerWidth
    beforeEach(() => {
      window.innerWidth = 500
    })
    afterEach(() => {
      window.innerWidth = width
    })

    it("keeps the header row with breadcrumbs and the chat toggle on a workspace", () => {
      useTabStore.setState({ activeProjectId: "p1" })
      renderShell()
      expect(screen.getByRole("navigation", { name: "breadcrumb" })).toBeInTheDocument()
      expect(screen.getByRole("button", { name: /chat/i })).toBeInTheDocument()
    })
  })
})
