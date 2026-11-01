/**
 * LogViewer: the truncation notice and row identity across buffer drops. The
 * rest of the viewer (toolbar, filter, autoscroll) is exercised indirectly
 * through RunPage.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/workspace"
import { LogViewer } from "./LogViewer"

let sseState = { lines: [] as string[], status: "open" as const, dropped: 0, reconnect: vi.fn() }

vi.mock("@/lib/api/sse", () => ({
  useEventSource: () => sseState,
}))

// LogViewer's query/wrap fields live in the tab, so it needs one to render in,
// though no test here writes to them.
const renderInTab = (runId: string, cancelling = false) =>
  render(
    <TabProvider groupId="g1" entry={{ key: `run:${runId}`, desc: { kind: "run", runId, projectId: "p1" }, state: { fields: {}, scratch: {} } }} isFocused>
      <LogViewer runId={runId} cancelling={cancelling} />
    </TabProvider>,
  )

describe("LogViewer row identity across ring-buffer drops", () => {
  it("keeps a surviving line in its own node when the buffer drops its head", () => {
    sseState = {
      lines: ["alpha", "bravo", "charlie", "delta", "echo"],
      status: "open",
      dropped: 0,
      reconnect: vi.fn(),
    }
    const { rerender } = renderInTab("r1")
    const bravoNode = screen.getByText("bravo")

    sseState = {
      lines: ["bravo", "charlie", "delta", "echo", "foxtrot"],
      status: "open",
      dropped: 1,
      reconnect: vi.fn(),
    }
    rerender(
      <TabProvider groupId="g1" entry={{ key: "run:r1", desc: { kind: "run", runId: "r1", projectId: "p1" }, state: { fields: {}, scratch: {} } }} isFocused>
        <LogViewer runId="r1" />
      </TabProvider>,
    )

    expect(screen.getByText("bravo")).toBe(bravoNode)
    expect(screen.getByText("foxtrot")).toBeInTheDocument()
  })
})

describe("LogViewer truncation notice", () => {
  it("shows the notice when lines were dropped", () => {
    sseState = { lines: ["a"], status: "open", dropped: 120, reconnect: vi.fn() }
    renderInTab("r1")

    expect(screen.getByText(/120 earlier lines dropped from this view/)).toBeInTheDocument()
  })

  it("shows no notice when nothing was dropped", () => {
    sseState = { lines: ["a"], status: "open", dropped: 0, reconnect: vi.fn() }
    renderInTab("r1")

    expect(screen.queryByText(/dropped/)).not.toBeInTheDocument()
  })
})

describe("LogViewer status strip", () => {
  it("reads streaming for a live stream", () => {
    sseState = { lines: ["a", "b"], status: "open", dropped: 0, reconnect: vi.fn() }
    renderInTab("r1")
    expect(screen.getByText("streaming · 2 lines")).toBeInTheDocument()
  })

  it("reads cancelling while the stream is open and a cancel is pending", () => {
    sseState = { lines: ["a", "b"], status: "open", dropped: 0, reconnect: vi.fn() }
    renderInTab("r1", true)
    expect(screen.getByText("cancelling · 2 lines")).toBeInTheDocument()
  })

  it("keeps the ended label once the stream is done", () => {
    sseState = { lines: ["a"], status: "done" as never, dropped: 0, reconnect: vi.fn() }
    renderInTab("r1", true)
    expect(screen.getByText("stream ended · 1 lines")).toBeInTheDocument()
  })
})
