/**
 * The shell header breadcrumbs. The root crumb derives from the pathname and
 * the trailing segments come from the breadcrumb store.
 */
import { render, screen } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { testQueryClient, stubFetch } from "@/test/query-harness"
import { beforeEach, describe, expect, it } from "vitest"
import { useBreadcrumbStore } from "@/stores/breadcrumb"
import { useTabStore } from "@/workspace/store"
import { AppShell, ShellBreadcrumbs } from "./AppShell"

beforeEach(() => {
  useBreadcrumbStore.setState({ segments: [] })
})

function renderCrumbs(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <ShellBreadcrumbs />
    </MemoryRouter>,
  )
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

  it("renders a trailing segment without href as the current page", () => {
    useBreadcrumbStore.setState({ segments: [{ label: "grid.nc" }] })
    renderCrumbs("/projects/p1/networks/n1")
    const page = screen.getByText("grid.nc")
    expect(page).toHaveAttribute("aria-current", "page")
    expect(page.closest("a")).toBeNull()
  })

  it("renders a trailing segment with href as a link", () => {
    useBreadcrumbStore.setState({
      segments: [{ label: "grid.nc", href: "/projects/p1/networks/n1" }, { label: "Statistics" }],
    })
    renderCrumbs("/projects/p1/networks/n1")
    expect(screen.getByRole("link", { name: "grid.nc" })).toHaveAttribute("href", "/projects/p1/networks/n1")
    expect(screen.getByText("Statistics")).toHaveAttribute("aria-current", "page")
  })

  it("lets the nav and list shrink below their content width", () => {
    renderCrumbs("/projects/p1")
    const nav = screen.getByRole("navigation", { name: "breadcrumb" })
    expect(nav.className).toContain("min-w-0")
    expect(nav.className).toContain("flex-1")
    const list = nav.querySelector("ol")
    expect(list?.className).toContain("min-w-0")
  })

  it("gives only the first trailing crumb room to shrink and truncate, a long chain included", () => {
    useBreadcrumbStore.setState({
      segments: [
        { label: "A very long project name that would overflow a narrow viewport", href: "/projects/p1" },
        { label: "Settings", href: "/settings" },
        { label: "config.validator.yaml" },
      ],
    })
    renderCrumbs("/projects/p1")

    // Shrink-only, not flex-1: growing too would pull the trailing crumbs
    // apart from it once there is slack, instead of staying contiguous. No
    // grow/shrink utility at all keeps the item's default flex (grow 0,
    // shrink 1, basis auto), so min-w-0 alone is what lets it shrink.
    const projectItem = screen.getByRole("link", { name: /very long project name/i }).closest("li")
    expect(projectItem?.className).not.toContain("flex-1")
    expect(projectItem?.className).not.toContain("grow")
    expect(projectItem?.className).toContain("min-w-0")

    const middleItem = screen.getByRole("link", { name: "Settings" }).closest("li")
    expect(middleItem?.className).toContain("shrink-0")

    const currentItem = screen.getByText("config.validator.yaml").closest("li")
    expect(currentItem?.className).toContain("shrink-0")
  })
})

describe("AppShell chat toggle", () => {
  const renderShell = () => {
    stubFetch()
    return render(
      <QueryClientProvider client={testQueryClient()}>
        <MemoryRouter initialEntries={["/projects/p1"]}>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/projects/:projectId/*" element={null} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it("shows no chat toggle on a project route whose workspace never mounted (404)", () => {
    useTabStore.setState({ activeProjectId: null })
    renderShell()
    expect(screen.queryByRole("button", { name: /chat/i })).not.toBeInTheDocument()
  })

  it("shows the chat toggle while a project workspace is active", () => {
    useTabStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(screen.getByRole("button", { name: /chat/i })).toBeInTheDocument()
  })
})
