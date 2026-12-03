/** The basemap preference and the maplibre style it resolves to. */
import { useEffect, useMemo, useState } from "react"
import type { MapOptions } from "maplibre-gl"
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"
import { useIsDark } from "@/lib/theme"

export const BASEMAPS = ["light", "dark", "none"] as const
export type Basemap = (typeof BASEMAPS)[number]

/** maplibre-gl re-exports MapOptions but not the style type itself. */
type StyleSpecification = Exclude<NonNullable<MapOptions["style"]>, string>
export type BasemapStyle = string | StyleSpecification

/** The tile style per themed basemap; null while unknown (settings not loaded, or none configured). */
export interface StyleUrls {
  light: string | null
  dark: string | null
}

interface BasemapState {
  /** The explicit pick, or null to follow the theme. */
  basemap: Basemap | null
  set: (basemap: Basemap) => void
}

export const isBasemap = (v: unknown): v is Basemap => (BASEMAPS as readonly unknown[]).includes(v)

/** A known basemap survives; anything else goes back to following the theme. */
function parse(raw: unknown): Partial<BasemapState> {
  const basemap = isRecord(raw) ? raw.basemap : null
  return { basemap: isBasemap(basemap) ? basemap : null }
}

export const useBasemapStore = create<BasemapState>()(
  persist(
    (set) => ({ basemap: null, set: (basemap) => set({ basemap }) }),
    persisted<BasemapState, Pick<BasemapState, "basemap">>("pypsa-basemap", parse, (s) => ({
      basemap: s.basemap,
    })),
  ),
)

/** The effective basemap: the explicit pick, else the theme's own. */
export function useBasemap(): {
  basemap: Basemap
  explicit: boolean
  set: (basemap: Basemap) => void
} {
  const stored = useBasemapStore((s) => s.basemap)
  const set = useBasemapStore((s) => s.set)
  const isDark = useIsDark()
  return { basemap: stored ?? (isDark ? "dark" : "light"), explicit: stored !== null, set }
}

function basemapStyle(choice: Basemap, urls: StyleUrls, ground: string): BasemapStyle {
  const url = choice === "light" ? urls.light : choice === "dark" ? urls.dark : null
  return (
    url ?? {
      version: 8,
      sources: {},
      layers: [{ id: "ground", type: "background", paint: { "background-color": ground } }],
    }
  )
}

/** The ground colour as rgb(), since maplibre rejects the style over the oklch() Chrome keeps. */
function resolveThemeColor(varName: string): string {
  const probe = document.createElement("div")
  probe.style.backgroundColor = `var(${varName})`
  document.body.appendChild(probe)
  const color = getComputedStyle(probe).backgroundColor
  probe.remove()
  const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true })
  if (!ctx) return color
  ctx.fillStyle = color
  ctx.fillRect(0, 0, 1, 1)
  const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data
  return `rgba(${r}, ${g}, ${b}, ${a / 255})`
}

/** The style the current basemap choice loads, re-resolved when the pick, the theme or the URLs change. */
export function useBasemapStyle(urls: StyleUrls): BasemapStyle {
  const { basemap } = useBasemap()
  const isDark = useIsDark()
  // Re-measure once the `.dark` class has landed.
  const [ground, setGround] = useState(() => resolveThemeColor("--canvas"))
  useEffect(() => {
    setGround(resolveThemeColor("--canvas"))
  }, [isDark])
  const { light, dark } = urls
  return useMemo(
    () => basemapStyle(basemap, { light, dark }, ground),
    [basemap, light, dark, ground],
  )
}
