/**
 * useLogStream: the bounded ring buffer, the throttled flush and the backend's
 * `done` event, run through the scripted EventSource.
 */
import { act, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { useLogStream } from "./runs"

beforeEach(() => {
  vi.useFakeTimers()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const last = () => ScriptedEventSource.instances.at(-1)!
const flush = () => act(async () => void (await vi.advanceTimersByTimeAsync(300)))

describe("useLogStream", () => {
  it("stays idle with no url", () => {
    const { result } = renderHook(() => useLogStream(null))
    expect(result.current.status).toBe("idle")
    expect(ScriptedEventSource.instances).toHaveLength(0)
  })

  it("reports connecting, then open", async () => {
    const { result } = renderHook(() => useLogStream("/logs"))
    expect(result.current.status).toBe("connecting")
    await act(async () => last().open())
    expect(result.current.status).toBe("open")
  })

  it("collects lines, splitting multi-line messages, on the flush tick", async () => {
    const { result } = renderHook(() => useLogStream("/logs"))
    await act(async () => {
      last().emitRaw("message", "one\ntwo")
      last().emitRaw("message", "three")
    })
    expect(result.current.lines).toEqual([])
    await flush()
    expect(result.current.lines).toEqual(["one", "two", "three"])
  })

  it("keeps the buffer bounded and counts what it dropped", async () => {
    const { result } = renderHook(() => useLogStream("/logs"))
    await act(async () => {
      for (let i = 0; i < 60; i++) {
        last().emitRaw("message", Array.from({ length: 100 }, (_, j) => `l${i}-${j}`).join("\n"))
      }
    })
    await flush()
    expect(result.current.lines).toHaveLength(5000)
    expect(result.current.dropped).toBe(1000)
    expect(result.current.lines.at(-1)).toBe("l59-99")
    expect(result.current.lines).not.toContain("l0-0")
  })

  it("ends on done, flushes at once and closes the stream", async () => {
    const { result } = renderHook(() => useLogStream("/logs"))
    const source = last()
    await act(async () => {
      source.emitRaw("message", "last line")
      source.emitRaw("done", "")
    })
    expect(result.current.status).toBe("done")
    expect(source.closed).toBe(true)
    expect(result.current.lines).toEqual(["last line"])
  })

  it("closes the stream on unmount", () => {
    const { unmount } = renderHook(() => useLogStream("/logs"))
    const source = last()
    unmount()
    expect(source.closed).toBe(true)
  })

  it("starts fresh and empties the buffer when the url changes", async () => {
    const { result, rerender } = renderHook(({ url }) => useLogStream(url), {
      initialProps: { url: "/logs/a" },
    })
    await act(async () => last().emitRaw("message", "from a"))
    await flush()
    expect(result.current.lines).toEqual(["from a"])
    rerender({ url: "/logs/b" })
    expect(result.current.lines).toEqual([])
    expect(last().url).toBe("/logs/b")
  })
})
