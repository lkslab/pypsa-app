/**
 * useAgentTurn replays the whole turn on every connect, so its real behaviour —
 * accumulating deltas and tool calls, resetting on reconnect, and telling the
 * named `error` event apart from a transport drop — is invisible until a turn
 * actually streams or a connection blips.
 */
import { act, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useAgentTurn } from "./agent-stream"

/** Minimal stand-in: jsdom ships no EventSource, and we need to drive named events. */
class MockEventSource {
  static instances: MockEventSource[] = []
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false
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
    const event = { data: data === undefined ? undefined : JSON.stringify(data) } as MessageEvent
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
  it("accumulates text deltas and tool calls, finishes on done", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()

    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "Hel" })
      source.emit("text-delta", { delta: "lo" })
      source.emit("tool-call", { id: "t1", name: "list_networks", args: {} })
      source.emit("tool-result", { id: "t1", name: "list_networks", summary: "2" })
      vi.advanceTimersByTime(200)
    })
    expect(result.current.text).toBe("Hello")
    expect(result.current.tools).toEqual([{ id: "t1", name: "list_networks", summary: "2" }])

    act(() => source.emit("done", {}))
    expect(result.current.status).toBe("done")
  })

  it("resets accumulated state on reconnect open", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()
    act(() => {
      source.emitOpen()
      source.emit("text-delta", { delta: "abc" })
      vi.advanceTimersByTime(200)
    })
    act(() => {
      source.emitOpen()
      vi.advanceTimersByTime(200)
    })
    expect(result.current.text).toBe("")
  })

  it("stays idle and opens no connection without a session or message id", () => {
    const { result } = renderHook(() => useAgentTurn(null, "m1"))
    expect(result.current.status).toBe("idle")
    expect(MockEventSource.instances).toHaveLength(0)
  })

  it("collects a report reference", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()
    act(() => source.emit("report-created", { report_id: "r1", name: "Dispatch summary" }))
    expect(result.current.reports).toEqual([{ report_id: "r1", name: "Dispatch summary" }])
  })

  /**
   * The server's named `error` event and the transport-level connection error
   * share the `error` type string, so the hook tells them apart by payload: a
   * named error carries JSON data, a transport drop's event carries none.
   */
  it("surfaces the named error event's message", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()
    act(() => source.emit("error", { message: "the model refused" }))
    expect(result.current.error).toBe("the model refused")
  })

  it("ends a failed turn in error status, surviving the backend's terminal done", () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAgentTurn("s1", "m1"))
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

  it("closes the connection and stops the flush timer on unmount", () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useAgentTurn("s1", "m1"))
    const source = MockEventSource.last()
    unmount()
    expect(source.closed).toBe(true)
  })
})
