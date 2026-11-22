/**
 * The basemaps a geo payload names, loaded on first use and registered with ECharts once per id.
 */
import { loadEcharts, type EchartsModule } from "@/components/chart"

export type GeoJson = Parameters<EchartsModule["registerMap"]>[1]

/** Every basemap by id; the app and the SVG gallery both register through this table. */
export const BASEMAPS: Record<string, () => Promise<{ default: GeoJson }>> = {
  europe_countries: () => import("./europe_countries.json") as Promise<{ default: GeoJson }>,
}

const registered = new Map<string, Promise<void>>()

/** Resolves once `id` is registered; a failed load is forgotten so the next mount retries it. */
export function ensureBasemap(id: string): Promise<void> {
  const pending = registered.get(id)
  if (pending) return pending
  const load = BASEMAPS[id]
  if (!load) return Promise.reject(new Error(`no basemap named "${id}"`))
  const registering = Promise.all([loadEcharts(), load()])
    .then(([echarts, geojson]) => {
      echarts.registerMap(id, geojson.default)
    })
    .catch((error: unknown) => {
      registered.delete(id)
      throw error
    })
  registered.set(id, registering)
  return registering
}
