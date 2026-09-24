import { afterEach, describe, expect, it, vi } from "vitest"

// The global setup mocks this module to "available" for every test that mounts
// the map lens; this file tests the real probe.
vi.unmock("@/features/map/webgl")

const { resetWebgl2Probe, webgl2Available } = await import("./webgl")

describe("webgl2Available", () => {
  afterEach(() => {
    vi.restoreAllMocks()
    resetWebgl2Probe()
  })

  it("is true when the canvas hands out a webgl2 context", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as WebGL2RenderingContext)
    expect(webgl2Available()).toBe(true)
  })

  it("is false when the canvas returns no context", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null)
    expect(webgl2Available()).toBe(false)
  })

  it("is false when getContext throws", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(webgl2Available()).toBe(false)
  })

  it("memoises the first answer", () => {
    const spy = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null)
    expect(webgl2Available()).toBe(false)
    expect(webgl2Available()).toBe(false)
    expect(spy).toHaveBeenCalledTimes(1)
  })
})
