/** `useAgentTurn` resumes by cursor and folds the seven frames, every fixture a complete `WireFrame` so a dropped payload key fails `tsc -b`. */
import { act, renderHook } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { settledFrame } from "@/test/scripted-event-source"
import { keys } from "./queries/keys"
import { useAgentTurn } from "./agent-stream"
import type { AgentMessageResponse, MessageFailure, MessagePart, ToolCallPart, TurnOutcome, WireFrame } from "./client"
import type { ToolEffectContext } from "./tool-effects"

/** A fresh client per test, since `useAgentTurn` reads it through context. */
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

  /** The SSE name comes from the event itself, as on the wire. */
  emit(event: WireFrame) {
    this.emitRaw(event.event, JSON.stringify(event))
  }

  /** A raw frame, for the malformed-JSON cases. */
  emitRaw(type: string, text: string) {
    this.listeners[type]?.forEach((fn) => fn({ data: text } as MessageEvent))
  }

  emitOpen() {
    this.onopen?.()
  }

  /** A transport drop: the browser fires `error` on the source, with no payload. */
  emitTransportError() {
    this.onerror?.()
  }

  close() {
    this.closed = true
  }

  static last() {
    return MockEventSource.instances.at(-1)!
  }
}

const delta = (d: string, message_id = "m1"): WireFrame => ({ event: "text-delta", message_id, delta: d })
const part = (index: number, p: MessagePart, message_id = "m1"): WireFrame => ({
  event: "part",
  message_id,
  index,
  part: p,
})
const call = (id: string, name = "list_networks", extra: Partial<ToolCallPart> = {}): ToolCallPart => ({
  type: "tool-call",
  id,
  name,
  args: {},
  summary: "",
  ...extra,
})
const result = (
  id: string,
  summary: string,
  touched: Extract<WireFrame, { event: "tool-result" }>["touched"] = [],
  message_id = "m1",
): WireFrame => ({ event: "tool-result", message_id, id, summary, touched })
const row = (
  status: AgentMessageResponse["status"],
  extra: Partial<AgentMessageResponse> = {},
): WireFrame => ({
  event: "message",
  message: {
    id: "m1",
    role: "assistant",
    parts: { version: 1, parts: [] },
    parts_seq: "0",
    active: true,
    status,
    created_at: "2026-01-01T00:00:00Z",
    ...extra,
  },
})
/** A settled row, the frame that ends a turn. */
const done = (outcome: TurnOutcome = "complete", extra: Partial<AgentMessageResponse> = {}): WireFrame =>
  settledFrame("m1", outcome, extra)
const failure = (kind: MessageFailure["kind"], message: string, status?: number | null): MessageFailure => ({
  kind,
  message,
  status,
})
const failed = (f: MessageFailure): WireFrame => settledFrame("m1", "error", { failure: f })
const chart = (title: string): MessagePart => ({
  type: "chart",
  project_id: "p1",
  title,
  directive: '::chart{source="statistics"}',
  definition: {
    source: "statistics",
    form: "bar",
    query: { metric: "installed_capacity", drop_zero: true, storage: false, weighting: "load" },
    networks: ["a.record"],
  },
})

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
  function setup(ctx?: ToolEffectContext) {
    vi.useFakeTimers()
    const hook = renderHook(() => useAgentTurn("s1", "m1", ctx), { wrapper })
    const source = MockEventSource.last()
    act(() => source.emitOpen())
    const flush = () => act(() => void vi.advanceTimersByTime(200))
    return { hook, source, flush }
  }

  it("folds deltas and part events into ordered parts", () => {
    const { hook, source, flush } = setup()

    act(() => {
      source.emit(delta("Hel"))
      source.emit(delta("lo"))
      source.emit(part(1, call("t1", "list_networks", { args: { limit: 5 } })))
      source.emit(result("t1", "2 networks"))
      source.emit(delta("Done."))
    })
    flush()

    expect(hook.result.current.parts).toEqual([
      { type: "text", text: "Hello" },
      { type: "tool-call", id: "t1", name: "list_networks", args: { limit: 5 }, summary: "2 networks" },
      { type: "text", text: "Done." },
    ])
    expect(hook.result.current.status).toBe("streaming")
  })

  it("sets a part at an existing index in place, with no identity logic", () => {
    const { hook, source, flush } = setup()

    act(() => {
      source.emit(part(0, chart("Capacity")))
      source.emit(delta("after"))
      source.emit(part(0, chart("Capacity v2")))
    })
    flush()

    expect(hook.result.current.parts).toEqual([chart("Capacity v2"), { type: "text", text: "after" }])
  })

  it("appends a part whose index is past the end", () => {
    const { hook, source, flush } = setup()

    act(() => source.emit(part(5, { type: "compaction" })))
    flush()

    expect(hook.result.current.parts).toEqual([{ type: "compaction" }])
  })

  it("patches each tool call's summary by id when results arrive out of order", () => {
    const { hook, source, flush } = setup()

    act(() => {
      source.emit(part(0, call("t1")))
      source.emit(part(1, call("t2", "get_statistics", { args: { metric: "capex" } })))
      source.emit(result("t2", "3 rows"))
      source.emit(result("t1", "2 networks"))
    })
    flush()

    expect(hook.result.current.parts).toEqual([
      { type: "tool-call", id: "t1", name: "list_networks", args: {}, summary: "2 networks" },
      { type: "tool-call", id: "t2", name: "get_statistics", args: { metric: "capex" }, summary: "3 rows" },
    ])
  })

  describe("tool effects", () => {
    const ctx: ToolEffectContext = { sessionId: "s1", projectId: "p1", boundReportId: "r1" }

    it("invalidates the touched resources' keys when a tool-result lands", () => {
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      const { source } = setup(ctx)

      act(() => {
        source.emit(part(0, call("t1", "write_file")))
        source.emit(result("t1", "ok", ["workdir", "session"]))
      })

      expect(invalidateSpy.mock.calls.map(([f]) => f?.queryKey)).toEqual([
        keys.projectWorkdirRoot("p1"),
        keys.agentSession("s1"),
      ])
    })

    it("invalidates nothing for an empty touched list", () => {
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      const { source } = setup(ctx)
      act(() => {
        source.emit(part(0, call("t1")))
        source.emit(result("t1", "ok"))
      })
      expect(invalidateSpy).not.toHaveBeenCalled()
    })

    it("invalidates nothing without a ctx", () => {
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      const { source } = setup()
      act(() => {
        source.emit(part(0, call("t1")))
        source.emit(result("t1", "ok", ["runs"]))
      })
      expect(invalidateSpy).not.toHaveBeenCalled()
    })

    it("fires once per id across a redelivery", () => {
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      const { source } = setup(ctx)

      act(() => {
        source.emit(part(0, call("t1", "write_file")))
        source.emit(result("t1", "ok", ["workdir"]))
      })
      expect(invalidateSpy.mock.calls.map(([f]) => f?.queryKey)).toEqual([keys.projectWorkdirRoot("p1")])
      invalidateSpy.mockClear()

      act(() => {
        source.emitOpen()
        source.emit(result("t1", "ok", ["workdir"]))
      })
      expect(invalidateSpy).not.toHaveBeenCalled()
    })

    it("does not fire for an open message frame's finished calls", () => {
      const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries")
      const { source } = setup(ctx)
      act(() => source.emit(row("streaming", { parts: { version: 1, parts: [call("t1", "write_file", { summary: "ok" })] } })))
      expect(invalidateSpy).not.toHaveBeenCalled()
    })
  })

  it("settles with the usage from the row's four token fields", () => {
    const { hook, source } = setup()
    const counts = { input_tokens: 1200, output_tokens: 340, cache_read_tokens: 5, cache_write_tokens: 6 }

    act(() => {
      source.emit(row("streaming"))
      source.emit(delta("hi"))
      source.emit(done("complete", counts))
    })

    expect(hook.result.current.usage).toEqual(counts)
    expect(hook.result.current.status).toBe("complete")
  })

  it.each<TurnOutcome>(["complete", "cancelled", "interrupted"])("ends %s on a settled message, publishing and closing", (outcome) => {
    const { hook, source } = setup()

    act(() => {
      source.emit(delta("hi"))
      source.emit(done(outcome))
    })

    expect(hook.result.current.status).toBe(outcome)
    expect(hook.result.current.parts).toEqual([{ type: "text", text: "hi" }])
    expect(hook.result.current.error).toBeNull()
    expect(source.closed).toBe(true)
  })

  it("keeps a failure's message on the settled error row", () => {
    const { hook, source, flush } = setup()

    act(() => {
      source.emit(delta("Look"))
      source.emit(failed(failure("provider", "boom", 500)))
    })
    flush()

    expect(hook.result.current.status).toBe("error")
    expect(hook.result.current.error).toBe("boom")
    expect(hook.result.current.configError).toBe(false)
    expect(source.closed).toBe(true)
  })

  it.each([400, 401, 403, 404, 422])("flags a provider status-%i failure as a model-settings problem", (status) => {
    const { hook, source } = setup()

    act(() => source.emit(failed(failure("provider", "no such model", status))))

    expect(hook.result.current.error).toBe("no such model")
    expect(hook.result.current.configError).toBe(true)
  })

  it.each([
    ["provider", 429],
    ["provider", 500],
    ["provider", null],
    ["timeout", undefined],
    ["refused", 400],
  ] as const)("does not flag a %s failure with status %s", (kind, status) => {
    const { hook, source } = setup()

    act(() => source.emit(failed(failure(kind, "nope", status))))

    expect(hook.result.current.configError).toBe(false)
    expect(hook.result.current.error).toBe("nope")
  })

  it("ignores every frame of a foreign message", () => {
    const { hook, source, flush } = setup()
    const foreign = failed(failure("provider", "boom", 400)) as Extract<WireFrame, { event: "message" }>
    const foreignFailure: WireFrame = { ...foreign, message: { ...foreign.message, id: "other" } }

    act(() => {
      source.emit(delta("x", "other"))
      source.emit(part(0, call("t1"), "other"))
      source.emit(result("t1", "ok", [], "other"))
      source.emit(foreignFailure)
    })
    flush()

    expect(hook.result.current.parts).toEqual([])
    expect(hook.result.current.status).toBe("streaming")
    expect(hook.result.current.error).toBeNull()
    expect(source.closed).toBe(false)
  })

  it("leaves usage null when the settled row recorded no token counts", () => {
    const { hook, source } = setup()
    act(() => source.emit(done("cancelled")))
    expect(hook.result.current.usage).toBeNull()
  })

  it("ignores a monitors frame", () => {
    const { hook, source } = setup()
    act(() => source.emit({ event: "monitors", monitors: [] }))
    expect(hook.result.current.status).toBe("streaming")
  })

  it("tolerates a single payload-less transport error", () => {
    const { hook, source, flush } = setup()

    act(() => {
      source.emit(delta("Look"))
      source.emitTransportError()
    })
    flush()

    expect(hook.result.current.status).toBe("streaming")
    expect(hook.result.current.error).toBeNull()
    expect(hook.result.current.parts).toEqual([{ type: "text", text: "Look" }])
  })

  it("errors immediately on a transport error once the source has fatally closed", () => {
    const { hook, source } = setup()

    act(() => {
      source.readyState = MockEventSource.CLOSED
      source.emitTransportError()
    })

    expect(hook.result.current.status).toBe("error")
    expect(hook.result.current.error).toBe("Connection to the assistant was lost.")
    expect(source.closed).toBe(true)
  })

  it("gives up after the reconnect cap of consecutive transport errors", () => {
    const { hook, source } = setup()

    act(() => {
      for (let i = 0; i < 6; i++) source.emitTransportError()
    })

    expect(hook.result.current.status).toBe("error")
    expect(hook.result.current.error).toBe("Connection to the assistant was lost.")
    expect(source.closed).toBe(true)
  })

  it("resets the transport error count on a reconnect open", () => {
    const { hook, source } = setup()

    act(() => {
      for (let i = 0; i < 5; i++) source.emitTransportError()
      source.emitOpen()
      for (let i = 0; i < 5; i++) source.emitTransportError()
    })

    expect(hook.result.current.status).toBe("streaming")
    expect(hook.result.current.error).toBeNull()
    expect(source.closed).toBe(false)
  })

  it.each(["text-delta", "message", "session"])("errors and closes on a malformed %s frame", (name) => {
    const { hook, source } = setup()

    act(() => source.emitRaw(name, "{not json"))

    expect(hook.result.current.status).toBe("error")
    expect(hook.result.current.error).toBe(`Received a malformed ${name} event from the server.`)
    expect(source.closed).toBe(true)
  })

  it("keeps parts across a reconnect and appends only the resumed events", () => {
    const { hook, source, flush } = setup()

    act(() => source.emit(delta("abc")))
    flush()
    act(() => {
      source.emitOpen()
      source.emit(delta("def"))
    })
    flush()

    expect(hook.result.current.parts).toEqual([{ type: "text", text: "abcdef" }])
  })

  it("renders the open message frame on a fresh mid-turn join, then folds the tail", () => {
    const { hook, source, flush } = setup()
    const tool = call("t1", "promote_network", { summary: "ok" })

    act(() =>
      source.emit(row("streaming", { parts: { version: 1, parts: [{ type: "text", text: "so far " }, tool] } })),
    )
    expect(hook.result.current.parts).toHaveLength(2)

    act(() => {
      source.emit(delta("more"))
      source.emit(part(3, call("t2")))
    })
    flush()
    expect(hook.result.current.parts).toEqual([
      { type: "text", text: "so far " },
      tool,
      { type: "text", text: "more" },
      call("t2"),
    ])
  })

  it("applies the session name on a session frame before the settle, which closes the source", () => {
    queryClient.setQueryData(keys.agentSession("s1"), { id: "s1", name: "" })
    const { hook, source } = setup()

    act(() => {
      source.emit(delta("hi"))
      source.emit({ event: "session", name: "A title", model: null })
    })
    expect(source.closed).toBe(false)
    expect(queryClient.getQueryData<{ name: string }>(keys.agentSession("s1"))?.name).toBe("A title")

    act(() => source.emit(done()))
    expect(source.closed).toBe(true)
    expect(hook.result.current.status).toBe("complete")
  })

  it("applies the project name on a project frame", () => {
    queryClient.setQueryData(keys.project("p1"), { id: "p1", name: "New project", name_is_default: true })
    const { source } = setup()

    act(() => source.emit({ event: "project", project_id: "p1", name: "Grid study" }))

    expect(queryClient.getQueryData<{ name: string }>(keys.project("p1"))?.name).toBe("Grid study")
  })

  it("stays idle and opens no connection without a session or message id", () => {
    const { result: idle } = renderHook(() => useAgentTurn(null, "m1"), { wrapper })
    expect(idle.current.status).toBe("idle")
    expect(idle.current.parts).toEqual([])
    expect(MockEventSource.instances).toHaveLength(0)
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
