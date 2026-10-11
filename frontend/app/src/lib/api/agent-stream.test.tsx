/**
 * useAgentTurn resumes by cursor: a reconnect keeps its state and folds only
 * the resumed events, a fresh mid-turn join starts from a snapshot. Its real
 * behaviour is invisible until a turn actually streams or a connection blips.
 * That covers folding events into ordered parts, resuming, and telling a
 * cancel apart from a failure and from a transport drop.
 */
import { act, renderHook } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { keys } from "./queries/keys"
import { useAgentTurn } from "./agent-stream"
import type { ToolEffectContext } from "./tool-effects"

/** A fresh client per test — `useAgentTurn` reads it through context
 * (`useQueryClient`), not the app's module-level singleton, so a test can
 * spy on invalidations without touching shared state. */
let queryClient: QueryClient
function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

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
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe("useAgentTurn", () => {
  it("folds deltas and tool calls into ordered parts", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "Hel" })
      source.emit("text-delta", { delta: "lo" })
      source.emit("tool-call", { id: "t1", name: "list_networks", args: { limit: 5 } })
      source.emit("tool-result", { id: "t1", name: "list_networks", summary: "2 networks" })
      source.emit("text-delta", { delta: "Done." })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "text", text: "Hello" },
      { type: "tool-call", id: "t1", name: "list_networks", args: { limit: 5 }, summary: "2 networks" },
      { type: "text", text: "Done." },
    ])
    expect(result.current.status).toBe("streaming")
  })

  it("copies agent and parent_id onto a tagged tool-call part, and only then", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("tool-call", { id: "p1", name: "delegate", args: {} })
      source.emit("tool-call", {
        id: "c1",
        name: "read_file",
        args: {},
        agent: "diagnostician",
        parent_id: "p1",
      })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "tool-call", id: "p1", name: "delegate", args: {}, summary: "" },
      {
        type: "tool-call",
        id: "c1",
        name: "read_file",
        args: {},
        summary: "",
        agent: "diagnostician",
        parent_id: "p1",
      },
    ])
    expect(result.current.parts[0]).not.toHaveProperty("agent")
    expect(result.current.parts[0]).not.toHaveProperty("parent_id")
  })

  it("folds a change-card event into a change-card part", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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

  it("invalidates the project's workdir when a change-card event carries a project ctx", () => {
    // A tool other than write_file/edit_file (run_shell, run_python, …) can
    // still touch the tree, and only shows up as a change-card event.
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    renderHook(() => useAgentTurn("s1", "m1", { sessionId: "s1", projectId: "p1" }), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("change-card", {
        type: "change-card",
        files: [{ path: "results/output.txt", status: "added", additions: 1, deletions: 0 }],
        from_tree: "aaa",
        to_tree: "bbb",
      })
      vi.advanceTimersByTime(200)
    })

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: keys.projectWorkdirRoot("p1") })
    invalidateSpy.mockRestore()
  })

  it("invalidates nothing for a change-card event without a project in ctx", () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    renderHook(() => useAgentTurn("s1", "m1", { sessionId: "s1" }), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("change-card", { type: "change-card", files: [], from_tree: "aaa", to_tree: "bbb" })
      vi.advanceTimersByTime(200)
    })

    expect(invalidateSpy).not.toHaveBeenCalled()
    invalidateSpy.mockRestore()
  })

  it("folds a figure event into a figure part", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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

  it("folds a chart event into a chart part, replacing a repeat of the same chart_id", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()
    const event = {
      chart_id: "c1",
      project_id: "p1",
      title: "Capacity",
      directive: '::chart{id="c1"}',
      lint: null,
    }

    act(() => {
      source.emitOpen()
      source.emit("chart", event)
      source.emit("chart", { ...event, title: "Capacity v2" })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "chart", chart_id: "c1", project_id: "p1", title: "Capacity v2", directive: '::chart{id="c1"}' },
    ])
  })

  it("folds report-ref events into one chip per report_id and invalidates that report", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")

    act(() => {
      source.emitOpen()
      source.emit("report-ref", { report_id: "r1", name: "Findings", markdown: "one", updated_at: "t1" })
      vi.advanceTimersByTime(200)
    })
    act(() => {
      source.emit("report-ref", { report_id: "r1", name: "Findings 2", markdown: "two", updated_at: "t2" })
      source.emit("report-ref", { report_id: "r2", name: "Other", markdown: "x", updated_at: "t3" })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([
      { type: "report-ref", report_id: "r1", name: "Findings 2" },
      { type: "report-ref", report_id: "r2", name: "Other" },
    ])
    const calls = invalidateSpy.mock.calls.map(([f]) => f?.queryKey)
    expect(calls).toContainEqual(keys.report("r1"))
    invalidateSpy.mockRestore()
  })

  it("replaces a figure part with the same figure_id instead of appending a duplicate chip", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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

  describe("tool-effects table", () => {
    const ctx: ToolEffectContext = { sessionId: "s1", projectId: "p1", boundReportId: "r1" }

    /** Streams one tool-call/tool-result pair for `name` and returns every key
     * `invalidateQueries` was called with, as plain arrays for `toEqual`. */
    function fireTool(name: string, extraCtx: Partial<ToolEffectContext> = {}) {
      vi.useFakeTimers()
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      renderHook(() => useAgentTurn("s1", "m1", { ...ctx, ...extraCtx }), { wrapper })
      const source = MockEventSource.last()

      act(() => {
        source.emitOpen()
        source.emit("tool-call", { id: "t1", name, args: {} })
        source.emit("tool-result", { id: "t1", name, summary: "ok" })
        vi.advanceTimersByTime(200)
      })

      const calls = invalidateSpy.mock.calls.map(([f]) => f?.queryKey)
      invalidateSpy.mockRestore()
      return calls
    }

    it("invalidates runs, admin runs, this session and the project's contents for a run-dispatch tool", () => {
      expect(fireTool("snakemake")).toEqual([
        keys.runs(),
        keys.adminRuns(),
        keys.agentSession("s1"),
        keys.projectContents("p1"),
      ])
    })

    it("invalidates the workflow status and this session for clone_workflow", () => {
      expect(fireTool("clone_workflow")).toEqual([keys.workflowStatus("p1"), keys.agentSession("s1")])
    })

    it("invalidates the project's whole workdir for write_file and edit_file", () => {
      expect(fireTool("write_file")).toEqual([keys.projectWorkdirRoot("p1")])
      expect(fireTool("edit_file")).toEqual([keys.projectWorkdirRoot("p1")])
    })

    it("invalidates the bound report, the reports list and the project's contents when save_report settles on a bound session", () => {
      expect(fireTool("save_report")).toEqual([keys.report("r1"), keys.reports(), keys.projectContents("p1")])
    })

    it("invalidates the bound report, the reports list and the project's contents when edit_report settles", () => {
      expect(fireTool("edit_report")).toEqual([
        keys.report("r1"),
        keys.reports(),
        keys.projectContents("p1"),
      ])
    })

    it("leaves report queries alone for write_artifact and edit_artifact", () => {
      expect(fireTool("write_artifact")).toEqual([])
      expect(fireTool("edit_artifact")).toEqual([])
    })

    it("invalidates the report root and the project's contents when save_report settles on an unbound session", () => {
      expect(fireTool("save_report", { boundReportId: null })).toEqual([
        keys.reportRoot(),
        keys.reports(),
        keys.projectContents("p1"),
      ])
    })

    it("invalidates the project's figure list for create_figure, regenerate_figure and attach_figure", () => {
      expect(fireTool("create_figure")).toEqual([keys.projectFigures("p1")])
      expect(fireTool("regenerate_figure")).toEqual([keys.projectFigures("p1")])
      expect(fireTool("attach_figure")).toEqual([keys.projectFigures("p1")])
    })

    it("invalidates both network lists and the project's contents for promote_network", () => {
      expect(fireTool("promote_network")).toEqual([
        keys.networks(),
        keys.adminNetworks(),
        keys.projectContents("p1"),
      ])
    })

    it("invalidates this session for monitor", () => {
      expect(fireTool("monitor")).toEqual([keys.agentSession("s1")])
    })

    it("invalidates nothing for an unknown tool name", () => {
      expect(fireTool("list_networks")).toEqual([])
    })

    it("invalidates nothing without a ctx", () => {
      vi.useFakeTimers()
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
      const source = MockEventSource.last()

      act(() => {
        source.emitOpen()
        source.emit("tool-call", { id: "t1", name: "snakemake", args: {} })
        source.emit("tool-result", { id: "t1", name: "snakemake", summary: "ok" })
        vi.advanceTimersByTime(200)
      })

      expect(invalidateSpy).not.toHaveBeenCalled()
      invalidateSpy.mockRestore()
    })

    it("applies a tool-result's row only once when a resume redelivers it", () => {
      vi.useFakeTimers()
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      renderHook(() => useAgentTurn("s1", "m1", ctx), { wrapper })
      const source = MockEventSource.last()

      act(() => {
        source.emitOpen()
        source.emit("tool-call", { id: "t1", name: "promote_network", args: {} })
        source.emit("tool-result", { id: "t1", name: "promote_network", summary: "ok" })
        vi.advanceTimersByTime(200)
      })
      expect(invalidateSpy.mock.calls.map(([f]) => f?.queryKey)).toEqual([
        keys.networks(),
        keys.adminNetworks(),
        keys.projectContents("p1"),
      ])
      invalidateSpy.mockClear()

      // A resume redelivers the result - the fired-ids set survives `onopen`,
      // so the same call id must not invalidate again.
      act(() => {
        source.emitOpen()
        source.emit("tool-result", { id: "t1", name: "promote_network", summary: "ok" })
        vi.advanceTimersByTime(200)
      })
      expect(invalidateSpy).not.toHaveBeenCalled()
      invalidateSpy.mockRestore()
    })
  })

  it("patches each tool call's summary by id when results arrive out of order", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => source.emit("usage", { input_tokens: 1200, output_tokens: 340 }))
    expect(result.current.usage).toEqual({ input_tokens: 1200, output_tokens: 340 })
  })

  it("reports a cancelled turn as cancelled rather than as a failure", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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

  it.each([400, 401, 403, 404, 422])(
    "shows the trimmed provider message and flags a status-%i error as a model-settings problem",
    (status) => {
      vi.useFakeTimers()
      const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
      const source = MockEventSource.last()

      act(() => {
        source.emitOpen()
        source.emit("error", {
          kind: "provider",
          message: `  status_code: ${status}, model_name: x, body: {'error': 'no such model'}  `,
          status,
        })
        source.emit("done", {})
      })

      expect(result.current.status).toBe("error")
      expect(result.current.error).toBe(`status_code: ${status}, model_name: x, body: {'error': 'no such model'}`)
      expect(result.current.configError).toBe(true)
    },
  )

  it.each([429, 500, 503, null])("keeps the generic text and Retry for status %s", (status) => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("error", { kind: "provider", message: "status_code: 500, body: {'x': 1}", status })
      source.emit("done", {})
    })

    expect(result.current.configError).toBe(false)
    expect(result.current.error).not.toContain("status_code")
  })

  it("does not flag a non-provider 4xx-status error", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("error", { kind: "internal", message: "bad", status: 400 })
    })

    expect(result.current.configError).toBe(false)
  })

  it("tolerates a single payload-less transport error", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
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
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("usage", "{not json")
    })

    expect(result.current.status).toBe("error")
    expect(result.current.error).toBe("Received a malformed usage event from the server.")
    expect(source.closed).toBe(true)
  })

  it("keeps parts and usage across a reconnect and appends only the resumed events", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "abc" })
      source.emit("usage", { input_tokens: 1, output_tokens: 2 })
      vi.advanceTimersByTime(200)
    })
    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "def" })
      vi.advanceTimersByTime(200)
    })

    expect(result.current.parts).toEqual([{ type: "text", text: "abcdef" }])
    expect(result.current.usage).toEqual({ input_tokens: 1, output_tokens: 2 })
  })

  it("renders the snapshot parts on a fresh mid-turn join, then folds the tail", () => {
    vi.useFakeTimers()
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
    const ctx: ToolEffectContext = { sessionId: "s1", projectId: "p1" }
    const { result } = renderHook(() => useAgentTurn("s1", "m1", ctx), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("snapshot", {
        parts: [
          { type: "text", text: "so far " },
          { type: "tool-call", id: "t1", name: "promote_network", args: {}, summary: "ok" },
        ],
      })
    })
    expect(result.current.parts).toHaveLength(2)
    // The snapshot's calls ran before this viewer joined: no effects.
    expect(invalidateSpy).not.toHaveBeenCalled()

    act(() => {
      source.emit("text-delta", { delta: "more" })
      vi.advanceTimersByTime(200)
    })
    expect(result.current.parts).toEqual([
      { type: "text", text: "so far " },
      { type: "tool-call", id: "t1", name: "promote_network", args: {}, summary: "ok" },
      { type: "text", text: "more" },
    ])
    invalidateSpy.mockRestore()
  })

  it("applies titles on a title event before done, and done closes the source", () => {
    vi.useFakeTimers()
    queryClient.setQueryData(keys.agentSession("s1"), { id: "s1", name: null })
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emit("text-delta", { delta: "hi" })
      source.emit("title", { session_title: "A title", project_name: null, project_id: "p1" })
    })
    expect(source.closed).toBe(false)
    expect(queryClient.getQueryData<{ name: string }>(keys.agentSession("s1"))?.name).toBe("A title")

    act(() => source.emit("done", {}))
    expect(source.closed).toBe(true)
    expect(result.current.status).toBe("done")
  })

  it("ends cancelled on an error of kind cancelled followed by done", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emit("error", { kind: "cancelled", message: "Cancelled" })
      source.emit("done", {})
    })

    expect(result.current.status).toBe("cancelled")
    expect(source.closed).toBe(true)
  })

  it("stays idle and opens no connection without a session or message id", () => {
    const { result } = renderHook(() => useAgentTurn(null, "m1"), { wrapper })
    expect(result.current.status).toBe("idle")
    expect(result.current.parts).toEqual([])
    expect(MockEventSource.instances).toHaveLength(0)
  })

  it("finishes on done and closes the source", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()

    act(() => {
      source.emit("text-delta", { delta: "hi" })
      source.emit("done", {})
    })

    expect(result.current.status).toBe("done")
    expect(result.current.parts).toEqual([{ type: "text", text: "hi" }])
    expect(source.closed).toBe(true)
    expect(result.current.error).toBeNull()
  })

  it("closes the connection and stops the flush timer on unmount", () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useAgentTurn("s1", "m1"), { wrapper })
    const source = MockEventSource.last()
    unmount()
    expect(source.closed).toBe(true)
    expect(vi.getTimerCount()).toBe(0)
  })
})
