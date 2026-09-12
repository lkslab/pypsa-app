import { describe, expect, it, vi } from "vitest"

const setOption = vi.fn()
const dispose = vi.fn()
const resize = vi.fn()
const init = vi.fn(() => ({ setOption, dispose, resize }))
const loadState = vi.hoisted(() => ({ attempt: 0 }))

describe("loadEcharts", () => {
  // A rejected import (a chunk request lost to a network blip) must not be
  // cached forever -- a later call (a remount) needs to retry the import
  // rather than replaying the same rejection. Exercised through a real
  // module reload (resetModules + a fresh dynamic import) since the cache
  // this guards against lives at module scope, not in component state.
  it("clears the cached promise on rejection so a later call retries", async () => {
    vi.resetModules()
    vi.doMock("echarts", () => {
      loadState.attempt += 1
      if (loadState.attempt === 1) throw new Error("chunk load error")
      return { init }
    })
    vi.doMock("echarts/theme/dark", () => ({}))

    const fresh = await import("./load-echarts")

    // vitest wraps any factory-thrown error in its own generic message, so
    // this asserts on the retry behavior (a rejection, then a second call
    // that actually re-imports and succeeds) rather than the message text.
    await expect(fresh.loadEcharts()).rejects.toBeDefined()
    await expect(fresh.loadEcharts()).resolves.toBeDefined()
    expect(loadState.attempt).toBe(2)
  })
})
