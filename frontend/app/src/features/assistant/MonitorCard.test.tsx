/** MonitorCard's outer shell is the shared `EmbedCard`. A single clone monitor
 * keeps the row header-less. */
import { act, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MonitorResponse } from "@/lib/api/types"
import { LIST_META, RUN, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { MonitorCard } from "./MonitorCard"

const render = (ui: React.ReactElement) => renderApp(ui, { stub: http })

const MONITOR: MonitorResponse = {
  id: "m1",
  kind: "clone",
  name: "solve-network",
  started_at: new Date().toISOString(),
  state: "armed",
  subject_id: "s1",
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  // The card persists its collapse toggle per session, so a test that collapses it must not leave the key set.
  localStorage.clear()
})

describe("MonitorCard", () => {
  it("carries the shell classes on its root", () => {
    const { container } = render(<MonitorCard monitors={[MONITOR]} sessionId="sess-1" />)
    expect(container.querySelector("div")).toHaveClass(
      "rounded-lg",
      "border",
      "border-border",
      "bg-card",
    )
  })

  it("shows a fired clone monitor as done rather than still waiting", () => {
    render(
      <MonitorCard
        monitors={[{ ...MONITOR, state: "fired", settled_at: MONITOR.started_at }]}
        sessionId="sess-1"
      />,
    )
    expect(screen.getByText("Done")).toBeInTheDocument()
  })

  it("shows an expired clone monitor as timed out", () => {
    render(
      <MonitorCard
        monitors={[{ ...MONITOR, state: "expired", settled_at: MONITOR.started_at }]}
        sessionId="sess-1"
      />,
    )
    expect(screen.getByText("Timed out")).toBeInTheDocument()
  })

  it("gives a fired clone a success check and an expired one a warning triangle, not the same glyph", () => {
    const { container: fired } = render(
      <MonitorCard
        monitors={[{ ...MONITOR, state: "fired", settled_at: MONITOR.started_at }]}
        sessionId="sess-2"
      />,
    )
    expect(fired.querySelector("svg.text-success")).toBeInTheDocument()
    expect(fired.querySelector("svg.text-warning")).not.toBeInTheDocument()

    const { container: expired } = render(
      <MonitorCard
        monitors={[{ ...MONITOR, state: "expired", settled_at: MONITOR.started_at }]}
        sessionId="sess-3"
      />,
    )
    expect(expired.querySelector("svg.text-warning")).toBeInTheDocument()
    expect(expired.querySelector("svg.text-success")).not.toBeInTheDocument()
  })

  it("freezes a settled row's elapsed clock at settled_at instead of counting past it", () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date("2026-01-01T00:00:10Z"))
    render(
      <MonitorCard
        monitors={[
          {
            ...MONITOR,
            state: "fired",
            started_at: "2026-01-01T00:00:00Z",
            settled_at: "2026-01-01T00:00:05Z",
          },
        ]}
        sessionId="sess-4"
      />,
    )
    expect(screen.getByText("0:05")).toBeInTheDocument()

    act(() => {
      vi.advanceTimersByTime(3000)
    })
    expect(screen.getByText("0:05")).toBeInTheDocument()
  })

  it("drops the header spinner once every monitor in a multi-row card has settled", () => {
    const { container } = render(
      <MonitorCard
        monitors={[
          { ...MONITOR, id: "m1", state: "fired", settled_at: MONITOR.started_at },
          { ...MONITOR, id: "m2", kind: "clone", state: "expired", settled_at: MONITOR.started_at },
        ]}
        sessionId="sess-5"
      />,
    )
    // No spinner and no "Waiting on" wording once everything has settled -
    // the check glyph shouldn't contradict the label next to it.
    expect(screen.queryByText(/Waiting on/)).not.toBeInTheDocument()
    expect(screen.getByText(/Settled:/)).toBeInTheDocument()
    expect(container.querySelector("svg.animate-spin")).not.toBeInTheDocument()
  })

  it("keeps the header spinner while at least one monitor is still armed", () => {
    const { container } = render(
      <MonitorCard
        monitors={[
          { ...MONITOR, id: "m1", state: "fired", settled_at: MONITOR.started_at },
          { ...MONITOR, id: "m2", kind: "clone", state: "armed" },
        ]}
        sessionId="sess-6"
      />,
    )
    expect(container.querySelector("svg.animate-spin")).toBeInTheDocument()
  })

  it("counts monitors by kind in the summary", () => {
    http.route("/api/v1/runs/", { data: [], meta: LIST_META })
    http.route("/api/v1/runs/s1", { ...RUN, id: "s1" })
    render(
      <MonitorCard
        monitors={[
          { ...MONITOR, id: "m1", kind: "run" },
          { ...MONITOR, id: "m2" },
        ]}
        sessionId="sess-7"
      />,
    )
    expect(screen.getByText("Waiting on 1 run and 1 clone")).toBeInTheDocument()
  })
})

const RUN_MONITOR: MonitorResponse = {
  id: "mon-1",
  kind: "run",
  subject_id: "run-1",
  name: "cfg.yaml",
  state: "armed",
  started_at: "2026-08-17T09:00:00Z",
  run_status: "RUNNING",
}

const CLONE_MONITOR: MonitorResponse = {
  id: "mon-2",
  kind: "clone",
  subject_id: "proj-1",
  name: "Import network",
  state: "armed",
  started_at: "2026-08-17T09:00:00Z",
  run_status: null,
}

/** The card over the runs query a run row resolves its status and project through. */
describe("MonitorCard run rows", () => {
  const mountWithRuns = (
    monitors: MonitorResponse[],
    status: (typeof RUN)["status"] = "RUNNING",
    sessionId = "sess-runs",
  ) => {
    const run = { ...RUN, id: "run-1", status, configfile: "cfg.yaml" }
    http.route("/api/v1/runs/", { data: [run], meta: LIST_META })
    http.route("/api/v1/runs/run-1", run)
    return render(<MonitorCard monitors={monitors} sessionId={sessionId} />)
  }

  it("links a run row to its run tab and shows the runs view's badge", async () => {
    mountWithRuns([RUN_MONITOR])

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/run-1")
    expect(screen.getByText("Running")).toBeInTheDocument()
  })

  it("renders a clone row inert, with no link and no badge", async () => {
    mountWithRuns([RUN_MONITOR, CLONE_MONITOR])

    const clone = await screen.findByText("Import network")
    expect(clone.closest("a")).toBeNull()
    // Only the run row is a link; the clone carries no status badge.
    expect(await screen.findAllByRole("link")).toHaveLength(1)
  })

  it("remembers the collapsed toggle across a remount, opening expanded on a fresh key", async () => {
    const first = mountWithRuns([RUN_MONITOR, CLONE_MONITOR])
    const header = await screen.findByRole("button", { name: /waiting on/i })
    // No stored value on the first arm, so the card opens expanded.
    expect(header).toHaveAttribute("aria-expanded", "true")
    expect(screen.getByText("Import network")).toBeInTheDocument()

    await userEvent.click(header)
    expect(header).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Import network")).toBeNull()

    first.unmount()
    mountWithRuns([RUN_MONITOR, CLONE_MONITOR])
    const restored = await screen.findByRole("button", { name: /waiting on/i })
    expect(restored).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Import network")).toBeNull()
  })

  it("shows a fired run monitor's real status on the pending card", async () => {
    mountWithRuns(
      [{ ...RUN_MONITOR, state: "fired", settled_at: "2026-08-17T09:05:00Z" }],
      "COMPLETED",
    )

    expect(await screen.findByText("Completed")).toBeInTheDocument()
  })
})
