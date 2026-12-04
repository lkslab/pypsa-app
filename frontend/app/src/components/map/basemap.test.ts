/** The basemap preference and the style it resolves to. */
import { act, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useThemeStore } from "@/lib/theme"
import { useBasemap, useBasemapStore, useBasemapStyle } from "./basemap"

const URLS = { light: "https://tiles.test/light.json", dark: "https://tiles.test/dark.json" }

beforeEach(() => {
  localStorage.clear()
  useBasemapStore.setState({ basemap: null })
  useThemeStore.setState({ isDark: false })
})

describe("useBasemap", () => {
  it("follows the theme while unset", () => {
    const { result } = renderHook(() => useBasemap())
    expect(result.current).toMatchObject({ basemap: "light", explicit: false })
    act(() => useThemeStore.setState({ isDark: true }))
    expect(result.current).toMatchObject({ basemap: "dark", explicit: false })
  })

  it("keeps an explicit pick across a rehydrate", async () => {
    const { result } = renderHook(() => useBasemap())
    act(() => result.current.set("none"))
    expect(result.current).toMatchObject({ basemap: "none", explicit: true })
    // A fresh session keeps only the written blob.
    const blob = localStorage.getItem("pypsa-basemap")!
    useBasemapStore.setState({ basemap: null })
    localStorage.setItem("pypsa-basemap", blob)
    await useBasemapStore.persist.rehydrate()
    expect(useBasemapStore.getState().basemap).toBe("none")
  })

  it("resets a persisted value it does not know to following the theme", async () => {
    localStorage.setItem(
      "pypsa-basemap",
      JSON.stringify({ state: { basemap: "sepia" }, version: 0 }),
    )
    await useBasemapStore.persist.rehydrate()
    const { result } = renderHook(() => useBasemap())
    expect(result.current).toMatchObject({ basemap: "light", explicit: false })
  })
})

describe("useBasemapStyle", () => {
  it("resolves the picked URL and the ground-only style for none", () => {
    const { result } = renderHook(() => useBasemapStyle(URLS))
    expect(result.current).toBe(URLS.light)
    act(() => useBasemapStore.getState().set("dark"))
    expect(result.current).toBe(URLS.dark)
    act(() => useBasemapStore.getState().set("none"))
    expect(result.current).toMatchObject({
      version: 8,
      layers: [{ id: "ground", type: "background" }],
    })
  })

  it("falls back to the ground-only style while the chosen URL is missing", () => {
    const { result } = renderHook(() => useBasemapStyle({ light: null, dark: null }))
    expect(result.current).toMatchObject({ version: 8, layers: [{ id: "ground" }] })
  })

  describe("with a canvas", () => {
    afterEach(() => vi.restoreAllMocks())

    it("hands maplibre the ground colour as rgba, never the oklch the browser keeps", () => {
      const ctx = {
        fillRect: vi.fn(),
        getImageData: () => ({ data: [250, 251, 252, 255] }),
      } as unknown as CanvasRenderingContext2D
      vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as never)
      useBasemapStore.setState({ basemap: "none" })
      const { result } = renderHook(() => useBasemapStyle(URLS))
      expect(result.current).toMatchObject({
        layers: [{ paint: { "background-color": "rgba(250, 251, 252, 1)" } }],
      })
    })
  })
})
