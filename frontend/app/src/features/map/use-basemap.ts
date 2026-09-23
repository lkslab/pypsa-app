/**
 * Resolves a basemap choice to the maplibre style it loads. "none" needs no
 * network request at all, just a single background layer painted the app's
 * current ground colour, so the network still reads on a blank canvas.
 */
import { useEffect, useMemo, useState } from "react"
import { setWorkerUrl, type MapOptions } from "maplibre-gl"
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url"
import type { VersionResponse } from "@/lib/api/client"
import type { Basemap } from "./palette"

// maplibre resolves its worker script at runtime, a path Vite cannot see, so
// without this ?worker&url import the file is missing from the build and every
// basemap sits blank behind a 404 maplibre swallows. Module scope keeps the
// registration ahead of any Map construction.
setWorkerUrl(maplibreWorkerUrl)

/** maplibre-gl re-exports MapOptions but not the style type itself. */
export type StyleSpecification = Exclude<NonNullable<MapOptions["style"]>, string>

export function basemapStyle(
  choice: Basemap,
  _isDark: boolean,
  urls: { light: string; dark: string },
  ground: string,
): string | StyleSpecification {
  if (choice === "light") return urls.light
  if (choice === "dark") return urls.dark
  return {
    version: 8,
    sources: {},
    layers: [{ id: "ground", type: "background", paint: { "background-color": ground } }],
  }
}

/** The app's ground colour resolved to an actual rgb(), since a CSS custom
 * property read directly off :root comes back as the unresolved `oklch(...)`
 * source text rather than a colour maplibre's style parser accepts. */
function resolveThemeColor(varName: string): string {
  const probe = document.createElement("div")
  probe.style.backgroundColor = `var(${varName})`
  document.body.appendChild(probe)
  const color = getComputedStyle(probe).backgroundColor
  probe.remove()
  return color
}

export function useBasemapStyle(
  basemap: Basemap,
  isDark: boolean,
  version: VersionResponse | undefined,
): string | StyleSpecification {
  // Measuring the DOM is an effect, not a render computation. The lazy
  // initializer covers the first paint, the effect re-measures once the
  // `.dark` class the theme store toggles has actually landed.
  const [ground, setGround] = useState(() => resolveThemeColor("--canvas"))
  useEffect(() => {
    setGround(resolveThemeColor("--canvas"))
  }, [isDark])
  const urls = useMemo(
    () => ({ light: version?.map_style_url ?? "", dark: version?.map_style_url_dark ?? "" }),
    [version?.map_style_url, version?.map_style_url_dark],
  )
  return useMemo(() => basemapStyle(basemap, isDark, urls, ground), [basemap, isDark, urls, ground])
}
