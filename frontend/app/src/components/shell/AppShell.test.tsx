/**
 * The shell header breadcrumbs. The root crumb derives from the pathname and
 * the trailing segments come from the breadcrumb store.
 */
import { render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { useBreadcrumbStore } from "@/stores/breadcrumb"
import { ShellBreadcrumbs } from "./AppShell"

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

  it("roots the runs section at All runs", () => {
    renderCrumbs("/runs")
    expect(screen.getByRole("link", { name: "All runs" })).toHaveAttribute("href", "/runs")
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

  it("gives only the first trailing crumb room to shrink and truncate, a run's long chain included", () => {
    useBreadcrumbStore.setState({
      segments: [
        { label: "A very long project name that would overflow a narrow viewport", href: "/projects/p1" },
        { label: "Runs", href: "/projects/p1/overview?section=runs" },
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

    const runsItem = screen.getByRole("link", { name: "Runs" }).closest("li")
    expect(runsItem?.className).toContain("shrink-0")

    const currentItem = screen.getByText("config.validator.yaml").closest("li")
    expect(currentItem?.className).toContain("shrink-0")
  })
})
