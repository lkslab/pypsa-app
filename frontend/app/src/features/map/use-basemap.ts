/**
 * Resolves a basemap choice to the maplibre style it loads. "none" needs no
 * network request at all, just a single background layer painted the app's
 * current ground colour, so the network still reads on a blank canvas.
 */
import { setWorkerUrl, type MapOptions } from "maplibre-gl"
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url"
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
