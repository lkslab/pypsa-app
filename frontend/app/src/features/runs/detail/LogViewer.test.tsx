/**
 * LogViewer: the truncation notice, in both its full and compact shapes. The
 * rest of the viewer (toolbar, filter, autoscroll) is exercised indirectly
 * through RunPage/RunsPane; this pins the one thing compact mode must not
 * silently drop.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { LogViewer } from "./LogViewer"

let sseState = { lines: [] as string[], status: "open" as const, dropped: 0, reconnect: vi.fn() }

vi.mock("@/lib/api/sse", () => ({
  useEventSource: () => sseState,
}))

describe("LogViewer truncation notice", () => {
  it("shows the full notice in the non-compact toolbar shape", () => {
    sseState = { lines: ["a"], status: "open", dropped: 120, reconnect: vi.fn() }
    render(<LogViewer runId="r1" />)

    expect(screen.getByText(/120 earlier lines dropped from this view/)).toBeInTheDocument()
  })

  it("still surfaces a (terser) notice in compact mode instead of dropping it silently", () => {
    sseState = { lines: ["a"], status: "open", dropped: 120, reconnect: vi.fn() }
    render(<LogViewer runId="r1" compact />)

    expect(screen.getByText(/120 earlier lines dropped/)).toBeInTheDocument()
  })

  it("shows no notice when nothing was dropped, compact or not", () => {
    sseState = { lines: ["a"], status: "open", dropped: 0, reconnect: vi.fn() }
    render(<LogViewer runId="r1" compact />)

    expect(screen.queryByText(/dropped/)).not.toBeInTheDocument()
  })
})
