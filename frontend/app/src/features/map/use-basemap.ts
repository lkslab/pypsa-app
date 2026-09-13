/**
 * Resolves a basemap choice to the maplibre style it loads. "none" needs no
 * network request at all, just a single background layer painted the app's
 * current ground colour, so the network still reads on a blank canvas.
 */
import { setWorkerUrl, type MapOptions } from "maplibre-gl"
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url"
import type { Basemap } from "./palette"

// maplibre resolves its tile-processing worker relative to the running bundle
// at runtime, a path the bundler cannot see, so without this the worker file
// is absent from the build, its request 404s (an error maplibre swallows), and
// every basemap sits blank behind the network. The ?worker&url import makes
// Vite emit the worker as an asset; registering at module scope runs before
// any Map is constructed, since MapView imports this module.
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
