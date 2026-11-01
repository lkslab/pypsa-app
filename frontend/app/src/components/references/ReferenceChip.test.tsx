/**
 * The inline chip an entity reference directive renders as, a link with a
 * hover card once the id resolves against the active project, or a plain
 * span once it clearly does not.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, useLocation } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ReportResponse } from "@/lib/api/client"
import { EMPTY_CONTENTS, RUN, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { focusedGroup, useTabStore } from "@/workspace"
import { isRefKind } from "./kinds"
import { ReferenceChip } from "./ReferenceChip"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "p1" })
  // RunCard's hover body counts the run's own networks off the project
  // listing, so every test needs a standing route for it.
  http.route("/api/v1/projects/p1/networks", { data: [] })
})

afterEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
  vi.useRealTimers()
})

const setup = (kind: "run" | "network" | "report", id: string) =>
  render(<ReferenceChip kind={kind} id={id} />, { wrapper: wrapper(testQueryClient()) })

const REPORT: ReportResponse = {
  id: "rep1",
  name: "Overview",
  project_id: "p1",
  effective_role: "editor",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  markdown: [
    "# Title",
    "",
    "Some excerpt text.",
    "",
    "## Section one",
    "",
    '::chart{id="x"}',
    "",
    "## Section two",
    "",
  ].join("\n"),
}

describe("ReferenceChip", () => {
  it("renders a resolved run as a link with its configfile label and a status dot", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    setup("run", "r1")

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/r1")
    expect(link).toHaveTextContent("config/test/config.validator.yaml")
    expect(screen.getByRole("img", { name: "Completed" })).toBeInTheDocument()
  })

  it("renders a resolved network with its name and the PyPSA icon", async () => {
    http.route("/api/v1/projects/p1/networks", {
      data: [{ path: "n1", name: "Base network", state: "ready", origin: "workflow" }],
    })
    const { container } = setup("network", "n1")

    expect(await screen.findByText("Base network")).toBeInTheDocument()
    // The PyPSA mark is drawn by hand as a triangle with a node at each corner.
    // The three <circle> nodes are unique to it among the icons a chip can show.
    expect(container.querySelectorAll("svg circle")).toHaveLength(3)
  })

  it("decodes a percent-escaped ref id to find the network whose path carries the escaped character", async () => {
    http.route("/api/v1/projects/p1/networks", {
      data: [{ path: 'results/"special".record', name: "Special", state: "ready", origin: "workflow" }],
    })

    setup("network", 'results/%22special%22.record')

    expect(await screen.findByText("Special")).toBeInTheDocument()
  })

  it("says network missing for a network path the listing no longer holds", async () => {
    http.route("/api/v1/projects/p1/networks", { data: [] })
    setup("network", "results/gone.record")

    expect(await screen.findByText("Network missing")).toBeInTheDocument()
    expect(screen.queryByRole("link")).toBeNull()
  })

  it("renders a resolved report with its name", async () => {
    http.route("/api/v1/reports/rep1", REPORT)
    setup("report", "rep1")

    expect(await screen.findByText("Overview")).toBeInTheDocument()
  })

  it("renders a 404 as a not-found span with no link", async () => {
    http.route("/api/v1/runs/deadbeef-0000-0000-0000-000000000000", { detail: "not found" }, 404)
    setup("run", "deadbeef-0000-0000-0000-000000000000")

    expect(await screen.findByText("Run deadbeef not found")).toBeInTheDocument()
    expect(screen.queryByRole("link")).toBeNull()
  })

  it("treats an entity from another project as not found and never shows its name", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p2",
      configfile: "other-project-config.yaml",
    })
    setup("run", "r1")

    expect(await screen.findByText("Run r1 not found")).toBeInTheDocument()
    expect(screen.queryByText("other-project-config.yaml")).toBeNull()
  })

  it("shows the hover card only after the trigger delay, and Esc closes it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    setup("run", "r1")

    const link = await screen.findByRole("link")
    await user.hover(link)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    expect(screen.queryByText("Run · Completed")).toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(await screen.findByText("Run · Completed")).toBeInTheDocument()

    vi.useRealTimers()
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByText("Run · Completed")).toBeNull())
  })

  it("shows the report card's excerpt and section/chart counts", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/reports/rep1", REPORT)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    setup("report", "rep1")

    const link = await screen.findByRole("link")
    await user.hover(link)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(await screen.findByText("Some excerpt text.")).toBeInTheDocument()
    expect(screen.getByText("2 sections · 1 charts")).toBeInTheDocument()
    vi.useRealTimers()
  })

  it("opens a run of the project as a tab on click", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      configfile: "config/test/config.validator.yaml",
    })
    http.route("/api/v1/projects/p1/contents", {
      ...EMPTY_CONTENTS,
      runs: [{ id: "r1", workflow: RUN.workflow, status: RUN.status, created_at: RUN.created_at }],
    })
    useTabStore.getState().setActiveProject("p1")
    render(
      <MemoryRouter initialEntries={["/projects/p1"]}>
        <QueryClientProvider client={testQueryClient()}>
          <ReferenceChip kind="run" id="r1" />
          <LocationProbe />
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/r1")
    // The membership check answers from the contents query, so wait for it.
    await waitFor(async () => {
      await userEvent.click(link)
      expect(focusedGroup(useTabStore.getState()).activeKey).toBe("run:r1")
    })
    expect(screen.getByTestId("location").textContent).toBe("/projects/p1")
  })
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

describe("isRefKind", () => {
  it("accepts the table's reference kinds and nothing else", () => {
    for (const kind of ["network", "report", "run"]) expect(isRefKind(kind)).toBe(true)
    for (const kind of ["dashboard", "", "Network"]) expect(isRefKind(kind)).toBe(false)
  })
})
