/**
 * Resolves a basemap choice to the maplibre style it loads. "none" needs no
 * network request at all, just a single background layer painted the app's
 * current ground colour, so the network still reads on a blank canvas.
 */
import type { MapOptions } from "maplibre-gl"
import type { Basemap } from "./palette"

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
