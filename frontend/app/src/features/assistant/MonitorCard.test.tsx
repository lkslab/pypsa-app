/** MonitorCard's outer shell is the shared `EmbedCard`. A single task monitor
 * keeps the row header-less and needs no router or query provider. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { MonitorResponse } from "@/lib/api/client"
import { MonitorCard } from "./MonitorCard"

const MONITOR: MonitorResponse = {
  id: "m1",
  kind: "task",
  name: "solve-network",
  started_at: new Date().toISOString(),
  state: "armed",
  subject_id: "s1",
}

describe("MonitorCard", () => {
  it("carries the shell classes on its root", () => {
    const { container } = render(<MonitorCard monitors={[MONITOR]} sessionId="sess-1" />)
    expect(container.querySelector("div")).toHaveClass("rounded-lg", "border", "border-border", "bg-card")
  })

  it("shows a fired task monitor as done rather than still waiting", () => {
    render(<MonitorCard monitors={[{ ...MONITOR, state: "fired", settled_at: MONITOR.started_at }]} sessionId="sess-1" />)
    expect(screen.getByText("Done")).toBeInTheDocument()
  })

  it("shows an expired task monitor as timed out", () => {
    render(<MonitorCard monitors={[{ ...MONITOR, state: "expired", settled_at: MONITOR.started_at }]} sessionId="sess-1" />)
    expect(screen.getByText("Timed out")).toBeInTheDocument()
  })
})
