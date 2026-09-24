/** MonitorCard's outer shell is the shared `EmbedCard`. A single task monitor
 * keeps the row header-less and needs no router or query provider. */
import { render } from "@testing-library/react"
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
})
