import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { openStream, type StreamStatus } from "./stream"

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
const open = (onStatus?: (s: StreamStatus) => void, onOpen?: () => void) =>
  openStream("/s", { events: ["message", "done"], onEvent: vi.fn(), onStatus, onOpen })

describe("openStream", () => {
  it("reports open and calls onOpen", () => {
    const onStatus = vi.fn()
    const onOpen = vi.fn()
    const handle = open(onStatus, onOpen)
    expect(handle.status).toBe("connecting")
    last().open()
    expect(handle.status).toBe("open")
    expect(onStatus).toHaveBeenCalledWith("open")
    expect(onOpen).toHaveBeenCalledOnce()
  })

  it("delivers named and unnamed frames with their ids", () => {
    const onEvent = vi.fn()
    openStream("/s", { events: ["message", "done"], onEvent })
    last().emitRaw("message", "hi", "7-0")
    last().emitRaw("done", "", "8-0")
    expect(onEvent).toHaveBeenNthCalledWith(1, "message", "hi", "7-0")
    expect(onEvent).toHaveBeenNthCalledWith(2, "done", "", "8-0")
  })

  it("leaves a transient drop to the browser", () => {
    const handle = open()
    last().open()
    last().drop()
    expect(handle.status).toBe("connecting")
    vi.advanceTimersByTime(20000)
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })

  it("reopens a fatal close at 1 s, then 2 s, capping at 10 s", () => {
    open()
    const delays = [1000, 2000, 4000, 8000, 10000, 10000]
    for (const [i, d] of delays.entries()) {
      last().fail()
      vi.advanceTimersByTime(d - 1)
      expect(ScriptedEventSource.instances).toHaveLength(i + 1)
      vi.advanceTimersByTime(1)
      expect(ScriptedEventSource.instances).toHaveLength(i + 2)
    }
  })

  it("resets the backoff on open", () => {
    open()
    last().fail()
    vi.advanceTimersByTime(1000)
    last().fail()
    vi.advanceTimersByTime(2000)
    last().open()
    last().fail()
    vi.advanceTimersByTime(999)
    expect(ScriptedEventSource.instances).toHaveLength(3)
    vi.advanceTimersByTime(1)
    expect(ScriptedEventSource.instances).toHaveLength(4)
  })

  it("reconnect() closes and reopens", () => {
    const handle = open()
    const first = last()
    first.open()
    handle.reconnect()
    expect(first.closed).toBe(true)
    expect(handle.status).toBe("connecting")
    vi.advanceTimersByTime(1000)
    expect(ScriptedEventSource.instances).toHaveLength(2)
  })

  it("forced reconnects keep backing off across opens and frames until markSynced()", () => {
    const handle = open()
    last().open()
    handle.reconnect()
    vi.advanceTimersByTime(999)
    expect(ScriptedEventSource.instances).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(ScriptedEventSource.instances).toHaveLength(2)

    last().open()
    handle.reconnect()
    vi.advanceTimersByTime(1999)
    expect(ScriptedEventSource.instances).toHaveLength(2)
    vi.advanceTimersByTime(1)
    expect(ScriptedEventSource.instances).toHaveLength(3)

    last().open()
    last().emitRaw("message", "hi")
    handle.reconnect()
    vi.advanceTimersByTime(3999)
    expect(ScriptedEventSource.instances).toHaveLength(3)
    vi.advanceTimersByTime(1)
    expect(ScriptedEventSource.instances).toHaveLength(4)

    last().open()
    handle.markSynced()
    handle.reconnect()
    vi.advanceTimersByTime(1000)
    expect(ScriptedEventSource.instances).toHaveLength(5)
  })

  it("close() stops everything and schedules nothing", () => {
    const handle = open()
    last().fail()
    handle.close()
    vi.advanceTimersByTime(60000)
    expect(ScriptedEventSource.instances).toHaveLength(1)
    expect(handle.status).toBe("closed")

    const second = open()
    last().open()
    second.close()
    expect(last().closed).toBe(true)
    last().fail()
    vi.advanceTimersByTime(60000)
    expect(ScriptedEventSource.instances).toHaveLength(2)
  })
})
