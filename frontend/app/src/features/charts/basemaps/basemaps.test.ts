import { beforeEach, describe, expect, it, vi } from "vitest"

const registerMap = vi.fn()
vi.mock("@/components/chart", () => ({ loadEcharts: () => Promise.resolve({ registerMap }) }))

beforeEach(() => {
  vi.resetModules()
  registerMap.mockClear()
})

describe("ensureBasemap", () => {
  it("registers each basemap id exactly once however often it is asked for", async () => {
    const { ensureBasemap } = await import("./index")
    await Promise.all([ensureBasemap("europe_countries"), ensureBasemap("europe_countries")])
    await ensureBasemap("europe_countries")
    expect(registerMap).toHaveBeenCalledTimes(1)
    expect(registerMap).toHaveBeenCalledWith(
      "europe_countries",
      expect.objectContaining({ type: "FeatureCollection" }),
    )
  })

  it("rejects an unknown id", async () => {
    const { ensureBasemap } = await import("./index")
    await expect(ensureBasemap("nowhere")).rejects.toThrow('no basemap named "nowhere"')
  })
})
