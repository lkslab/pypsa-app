/** MonitorCard's outer shell is the shared `EmbedCard`. A single clone monitor
 * keeps the row header-less and needs no router or query provider. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { MonitorResponse } from "@/lib/api/client"
import { MonitorCard } from "./MonitorCard"

const MONITOR: MonitorResponse = {
  id: "m1",
  kind: "clone",
  name: "solve-network",
  started_at: new Date().toISOString(),
  state: "armed",
  subject_id: "s1",
}

afterEach(() => {
  vi.useRealTimers()
})

describe("MonitorCard", () => {
  it("carries the shell classes on its root", () => {
    const { container } = render(<MonitorCard monitors={[MONITOR]} sessionId="sess-1" />)
    expect(container.querySelector("div")).toHaveClass("rounded-lg", "border", "border-border", "bg-card")
  })

  it("shows a fired clone monitor as done rather than still waiting", () => {
    render(<MonitorCard monitors={[{ ...MONITOR, state: "fired", settled_at: MONITOR.started_at }]} sessionId="sess-1" />)
    expect(screen.getByText("Done")).toBeInTheDocument()
  })

  it("shows an expired clone monitor as timed out", () => {
    render(<MonitorCard monitors={[{ ...MONITOR, state: "expired", settled_at: MONITOR.started_at }]} sessionId="sess-1" />)
    expect(screen.getByText("Timed out")).toBeInTheDocument()
  })

  it("gives a fired clone a success check and an expired one a warning triangle, not the same glyph", () => {
    const { container: fired } = render(
      <MonitorCard monitors={[{ ...MONITOR, state: "fired", settled_at: MONITOR.started_at }]} sessionId="sess-2" />,
    )
    expect(fired.querySelector("svg.text-success")).toBeInTheDocument()
    expect(fired.querySelector("svg.text-warning")).not.toBeInTheDocument()

    const { container: expired } = render(
      <MonitorCard monitors={[{ ...MONITOR, state: "expired", settled_at: MONITOR.started_at }]} sessionId="sess-3" />,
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
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <MonitorCard monitors={[{ ...MONITOR, id: "m1", kind: "run" }, { ...MONITOR, id: "m2" }]} sessionId="sess-7" />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    expect(screen.getByText("Waiting on 1 run and 1 clone")).toBeInTheDocument()
  })
})
