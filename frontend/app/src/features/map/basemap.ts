const MAPTILER_KEY = import.meta.env.VITE_MAPTILER_KEY as string | undefined

/**
 * Keyless default: OpenFreeMap vector styles. Set VITE_MAPTILER_KEY to
 * upgrade to MapTiler basemaps without code changes.
 */
export function basemapStyle(dark: boolean): string {
  if (MAPTILER_KEY) {
    const id = dark ? "dataviz-dark" : "dataviz-light"
    return `https://api.maptiler.com/maps/${id}/style.json?key=${MAPTILER_KEY}`
  }
  return dark ? "https://tiles.openfreemap.org/styles/dark" : "https://tiles.openfreemap.org/styles/positron"
}
