/**
 * useEventSource backs the run log viewer. Its three pieces of real behaviour —
 * the bounded ring buffer, the throttled flush, and reconnecting a capped number
 * of times — are all invisible until a run produces a lot of output or the
 * stream drops, which is exactly when nobody wants to be debugging them.
 */
import { act, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useEventSource } from "./sse"

/** Minimal stand-in: jsdom ships no EventSource, and we need to drive the events. */
class FakeEventSource {
  static instances: FakeEventSource[] = []
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  private listeners: Record<string, (() => void)[]> = {}

  url: string

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, fn: () => void) {
    ;(this.listeners[type] ??= []).push(fn)
  }

  emit(type: string) {
    this.listeners[type]?.forEach((fn) => fn())
  }

  close() {
    this.closed = true
  }

  static get last() {
    return FakeEventSource.instances.at(-1)!
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  FakeEventSource.instances = []
  vi.stubGlobal("EventSource", FakeEventSource)
})

afterEach(() => {
  vi.useRealTimers()
})

/** The hook copies its buffer on a 250ms timer, so advance past one tick. */
const flush = async () => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300)
  })
}

describe("useEventSource", () => {
  it("stays idle with no url", () => {
    const { result } = renderHook(() => useEventSource(null))
    expect(result.current.status).toBe("idle")
    expect(FakeEventSource.instances).toHaveLength(0)
  })

  it("reports connecting, then open", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    expect(result.current.status).toBe("connecting")

    await act(async () => FakeEventSource.last.onopen?.())
    expect(result.current.status).toBe("open")
  })

  it("collects lines, splitting multi-line messages", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    await act(async () => {
      FakeEventSource.last.onmessage?.({ data: "one\ntwo" })
      FakeEventSource.last.onmessage?.({ data: "three" })
    })
    await flush()
    expect(result.current.lines).toEqual(["one", "two", "three"])
  })

  it("throttles the flush rather than re-rendering per message", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    await act(async () => FakeEventSource.last.onmessage?.({ data: "early" }))
    expect(result.current.lines).toEqual([])

    await flush()
    expect(result.current.lines).toEqual(["early"])
  })

  it("keeps the buffer bounded, dropping the oldest lines", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    await act(async () => {
      for (let i = 0; i < 60; i++) {
        FakeEventSource.last.onmessage?.({ data: Array.from({ length: 100 }, (_, j) => `l${i}-${j}`).join("\n") })
      }
    })
    await flush()
    expect(result.current.lines).toHaveLength(5000)
    // The newest line survives; the oldest is gone.
    expect(result.current.lines.at(-1)).toBe("l59-99")
    expect(result.current.lines).not.toContain("l0-0")
  })

  it("ends on the backend's done event and closes the stream", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    await act(async () => {
      FakeEventSource.last.onmessage?.({ data: "last line" })
      FakeEventSource.last.emit("done")
    })
    expect(result.current.status).toBe("done")
    expect(FakeEventSource.last.closed).toBe(true)
    // done flushes immediately rather than waiting for the timer.
    expect(result.current.lines).toEqual(["last line"])
  })

  it("reconnects after an error", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    await act(async () => FakeEventSource.last.onerror?.())
    expect(result.current.status).toBe("connecting")

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(FakeEventSource.instances.length).toBeGreaterThan(1)
  })

  it("stops retrying and reports an error once the cap is reached", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    for (let i = 0; i < 8; i++) {
      await act(async () => {
        FakeEventSource.last.onerror?.()
        await vi.advanceTimersByTimeAsync(20000)
      })
    }
    expect(result.current.status).toBe("error")
    expect(FakeEventSource.instances.length).toBeLessThanOrEqual(7)
  })

  it("caps consecutive failures, not drops over the life of the stream", async () => {
    const { result } = renderHook(() => useEventSource("/logs"))
    // Eight drops, each followed by a stream that comes back up: a long run on a
    // flaky link stays live however many times it has recovered.
    for (let i = 0; i < 8; i++) {
      await act(async () => {
        FakeEventSource.last.onerror?.()
        await vi.advanceTimersByTimeAsync(20000)
      })
      await act(async () => FakeEventSource.last.onopen?.())
    }
    expect(result.current.status).toBe("open")
  })

  it("closes the stream and stops the timers on unmount", async () => {
    const { unmount } = renderHook(() => useEventSource("/logs"))
    const source = FakeEventSource.last
    unmount()
    expect(source.closed).toBe(true)
  })

  it("starts a fresh stream and empties the buffer when the url changes", async () => {
    const { result, rerender } = renderHook(({ url }) => useEventSource(url), {
      initialProps: { url: "/logs/a" },
    })
    await act(async () => FakeEventSource.last.onmessage?.({ data: "from a" }))
    await flush()
    expect(result.current.lines).toEqual(["from a"])

    rerender({ url: "/logs/b" })
    expect(result.current.lines).toEqual([])
    expect(FakeEventSource.last.url).toBe("/logs/b")
  })
})
