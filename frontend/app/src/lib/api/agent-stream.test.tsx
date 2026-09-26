/**
 * useAgentTurn replays the whole turn on every connect. Its real behaviour is
 * invisible until a turn actually streams or a connection blips. That behaviour
 * covers folding events into ordered parts, resetting on reconnect, and telling
 * a cancel apart from a failure and from a transport drop.
 */
import type { ReactNode } from "react"
import { act, renderHook } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { keys } from "./queries/keys"
import { queryClient } from "./query-client"
import { useAgentTurn } from "./agent-stream"

// The hook reads the provider's QueryClient for the title cache writes.
const hookWrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
)

const renderTurn = (sessionId: string | null = "s1", messageId: string | null = "m1") =>
  renderHook(() => useAgentTurn(sessionId, messageId), { wrapper: hookWrapper })

/** Minimal stand-in, since jsdom ships no EventSource and named events need driving. */
class MockEventSource {
  static instances: MockEventSource[] = []
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 2
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  readyState: number = MockEventSource.OPEN
  url: string
  private listeners: Record<string, ((e: MessageEvent) => void)[]> = {}

  constructor(url: string, _init?: EventSourceInit) {
    this.url = url
    MockEventSource.instances.push(this)
  }

  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    ;(this.listeners[type] ??= []).push(fn)
  }

  emit(type: string, data?: unknown) {
    // A raw string passes through unchanged, so a test can hand the hook malformed JSON.
    const raw = data === undefined ? undefined : typeof data === "string" ? data : JSON.stringify(data)
    const event = { data: raw } as MessageEvent
    this.listeners[type]?.forEach((fn) => fn(event))
  }

  emitOpen() {
    this.onopen?.()
  }

  close() {
    this.closed = true
  }

  static last() {
    return MockEventSource.instances.at(-1)!
  }
}

beforeEach(() => {
  MockEventSource.instances = []
  vi.stubGlobal("EventSource", MockEventSource)
})

afterEach(() => {
  vi.useRealTimers()
})

describe("useAgentTurn", () => {
  it("folds deltas and tool calls into ordered parts", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "Hel" })
      source.emit("text-delta", { delta: "lo" })
      source.emit("tool-call", { id: "t1", name: "list_networks", args: { limit: 5 } })
      source.emit("tool-result", { id: "t1", name: "list_networks", summary: "2 networks" })
      source.emit("findings-updated", { report_id: "r1", project_id: "p1", name: "Findings" })
      source.emit("text-delta", { delta: "Done." })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "text", text: "Hello" },
      { type: "tool-call", id: "t1", name: "list_networks", args: { limit: 5 }, summary: "2 networks" },
      { type: "report-ref", report_id: "r1", name: "Findings" },
      { type: "text", text: "Done." },
    ])
    expect(result.current.status).toBe("streaming")
  })

  it("folds every findings update of a turn into one report link and refreshes the report", () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("findings-updated", { report_id: "r1", project_id: "p1" })
      source.emit("text-delta", { delta: "Filed." })
      source.emit("findings-updated", { report_id: "r1", project_id: "p1", name: "Findings" })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "report-ref", report_id: "r1", name: "Findings" },
      { type: "text", text: "Filed." },
    ])
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: keys.report("r1") })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: keys.reports() })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: keys.projectContents("p1") })
    invalidateSpy.mockRestore()
  })

  it("folds a change-card event into a change-card part", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("change-card", {
        type: "change-card",
        files: [{ path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 }],
        from_tree: "aaa",
        to_tree: "bbb",
      })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      {
        type: "change-card",
        files: [{ path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 }],
        from_tree: "aaa",
        to_tree: "bbb",
      },
    ])
  })

  it("folds a figure event into a figure part", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("figure", {
        figure_id: "abc123.png",
        name: "Capacity chart",
        caption: "Installed capacity by carrier",
        media_type: "image/png",
      })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      {
        type: "figure",
        figure_id: "abc123.png",
        name: "Capacity chart",
        caption: "Installed capacity by carrier",
        media_type: "image/png",
      },
    ])
  })

  it("replaces a figure part with the same figure_id instead of appending a duplicate chip", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("figure", {
        figure_id: "fig1",
        name: "Capacity chart",
        caption: "Draft",
        media_type: "image/png",
      })
      vi.advanceTimersByTime(200)
    })
    act(() => {
      source.emit("figure", {
        figure_id: "fig1",
        name: "Capacity chart",
        caption: "Final",
        media_type: "image/png",
      })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      {
        type: "figure",
        figure_id: "fig1",
        name: "Capacity chart",
        caption: "Final",
        media_type: "image/png",
      },
    ])
  })

  it("folds a plot event into a plot part, always appending", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("plot", {
        kind: "capacity",
        network_id: "n1",
        params: {},
        directive: "::plot{kind=capacity network=n1}",
      })
      source.emit("plot", {
        kind: "capacity",
        network_id: "n1",
        params: {},
        directive: "::plot{kind=capacity network=n1}",
      })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "plot", kind: "capacity", network_id: "n1", params: {}, directive: "::plot{kind=capacity network=n1}" },
      { type: "plot", kind: "capacity", network_id: "n1", params: {}, directive: "::plot{kind=capacity network=n1}" },
    ])
  })

  it("replaces a custom-figure part with the same figure_id and invalidates its report cache on every event", () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("custom-figure", {
        figure_id: "fig1",
        project_id: "p1",
        title: "Draft",
        directive: "::figure{id=fig1 project=p1}",
      })
      vi.advanceTimersByTime(200)
    })
    // A first custom-figure event for a figure_id has nothing in this turn to
    // replace, but it's exactly what a later-turn regenerate looks like, and
    // an open report node's cached query for that same bundle still needs
    // invalidating.
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: keys.projectFigure("p1", "fig1") })
    invalidateSpy.mockClear()

    act(() => {
      source.emit("custom-figure", {
        figure_id: "fig1",
        project_id: "p1",
        title: "Final",
        directive: "::figure{id=fig1 project=p1}",
      })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "custom-figure", figure_id: "fig1", project_id: "p1", title: "Final", directive: "::figure{id=fig1 project=p1}" },
    ])
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: keys.projectFigure("p1", "fig1") })
    invalidateSpy.mockRestore()
  })

  it("does not invalidate the report cache for an unrelated tool call", () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("tool-call", { id: "t1", name: "list_networks", args: {} })
      source.emit("tool-result", { id: "t1", name: "list_networks", summary: "2 networks" })
      vi.advanceTimersByTime(200)
    })

    expect(invalidateSpy).not.toHaveBeenCalledWith({ queryKey: keys.reportRoot() })
    invalidateSpy.mockRestore()
  })

  it("patches each tool call's summary by id when results arrive out of order", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("tool-call", { id: "t1", name: "list_networks", args: {} })
      source.emit("tool-call", { id: "t2", name: "get_statistics", args: { metric: "capex" } })
      source.emit("tool-result", { id: "t2", summary: "3 rows" })
      source.emit("tool-result", { id: "t1", summary: "2 networks" })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "tool-call", id: "t1", name: "list_networks", args: {}, summary: "2 networks" },
      {
        type: "tool-call",
        id: "t2",
        name: "get_statistics",
        args: { metric: "capex" },
        summary: "3 rows",
      },
    ])
  })

  it("surfaces the usage event's token counts", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => source.emit("usage", { input_tokens: 1200, output_tokens: 340 }))
    expect(result.current.usage).toEqual({ input_tokens: 1200, output_tokens: 340 })
  })

  it("reports a cancelled turn as cancelled rather than as a failure", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emit("error", { kind: "cancelled", message: "Cancelled" })
      source.emit("done", {})
    })

    expect(result.current.status).toBe("cancelled")
    expect(result.current.error).toBeNull()
  })

  /**
   * The server's named `error` event and the transport-level connection error
   * share the `error` type string, so the hook tells them apart by payload: a
   * named error carries JSON data, a transport drop's event carries none. A
   * payload-less drop only counts toward a reconnect cap, unless the source
   * is already closed, then it errors out immediately.
   */
  it("ends a failed turn in error status, surviving the backend's terminal done", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "Look" })
      source.emit("error", { kind: "provider", message: "boom" })
      source.emit("done", {})
      vi.advanceTimersByTime(200)
    })

    expect(result.current.status).toBe("error")
    expect(result.current.error).toBe("boom")
    expect(source.closed).toBe(true)
  })

  it("tolerates a single payload-less transport error", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "Look" })
      source.emit("error")
      vi.advanceTimersByTime(200)
    })

    expect(result.current.status).toBe("streaming")
    expect(result.current.error).toBeNull()
    expect(result.current.parts).toEqual([{ type: "text", text: "Look" }])
  })

  it("errors immediately on a payload-less error once the source has fatally closed", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.readyState = MockEventSource.CLOSED
      source.emit("error")
    })

    expect(result.current.status).toBe("error")
    expect(result.current.error).toBe("Connection to the assistant was lost.")
    expect(source.closed).toBe(true)
  })

  it("gives up after the reconnect cap of consecutive transport errors", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      for (let i = 0; i < 6; i++) source.emit("error")
    })

    expect(result.current.status).toBe("error")
    expect(result.current.error).toBe("Connection to the assistant was lost.")
    expect(source.closed).toBe(true)
  })

  it("resets the transport error count on a reconnect open", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      for (let i = 0; i < 5; i++) source.emit("error")
      source.emitOpen()
      for (let i = 0; i < 5; i++) source.emit("error")
    })

    expect(result.current.status).toBe("streaming")
    expect(result.current.error).toBeNull()
    expect(source.closed).toBe(false)
  })

  it("reports a malformed text-delta frame as an error and closes the source", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", "{not json")
    })

    expect(result.current.status).toBe("error")
    expect(result.current.error).toBe("Received a malformed text-delta event from the server.")
    expect(source.closed).toBe(true)
  })

  it("reports a malformed usage frame as an error", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("usage", "{not json")
    })

    expect(result.current.status).toBe("error")
    expect(result.current.error).toBe("Received a malformed usage event from the server.")
    expect(source.closed).toBe(true)
  })

  it("drops the previous connection's parts on reconnect open", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "abc" })
      source.emit("usage", { input_tokens: 1, output_tokens: 2 })
      vi.advanceTimersByTime(200)
    })
    act(() => {
      source.emitOpen()
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([])
    expect(result.current.usage).toBeNull()
  })

  it("stays idle and opens no connection without a session or message id", () => {
    const { result } = renderTurn(null)
    expect(result.current.status).toBe("idle")
    expect(result.current.parts).toEqual([])
    expect(MockEventSource.instances).toHaveLength(0)
  })

  it("finishes on done, holds the stream for a title, and closes quietly on the server's drop", () => {
    vi.useFakeTimers()
    const { result } = renderTurn()
    const source = MockEventSource.last()

    act(() => {
      source.emit("text-delta", { delta: "hi" })
      source.emit("done", {})
    })

    expect(result.current.status).toBe("done")
    expect(result.current.parts).toEqual([{ type: "text", text: "hi" }])
    // A `title` event may still follow, so the source stays open until the
    // server ends the stream.
    expect(source.closed).toBe(false)

    act(() => {
      source.emit("error")
    })

    expect(source.closed).toBe(true)
    expect(result.current.status).toBe("done")
    expect(result.current.error).toBeNull()
  })

  it("closes the connection and stops the flush timer on unmount", () => {
    vi.useFakeTimers()
    const { unmount } = renderTurn()
    const source = MockEventSource.last()
    unmount()
    expect(source.closed).toBe(true)
    expect(vi.getTimerCount()).toBe(0)
  })
})
