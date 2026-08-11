import type { Feature, FeatureCollection, LineString, Point } from "geojson"
import { useQuery } from "@tanstack/react-query"
import { api, unwrap, type ComponentDataResponse } from "@/lib/api/client"
import { getComponentSpec, type MarkerShape } from "@/lib/registry/components"

const CHUNK = 500
const MAX_PARALLEL = 4

const EDGE_COMPONENTS = ["Line", "Link", "Transformer"] as const
const INJECTOR_COMPONENTS = ["Generator", "Load", "StorageUnit", "Store"] as const
const CAP_COLUMNS = ["s_nom_opt", "s_nom", "p_nom_opt", "p_nom"]

type Row = Record<string, unknown> & { __name: string }

async function fetchComponentRows(networkId: string, component: string): Promise<Row[]> {
  const fetchPage = async (offset: number): Promise<ComponentDataResponse> =>
    unwrap(
      await api.GET("/api/v1/networks/{network_id}/components/{component_name}", {
        params: {
          path: { network_id: networkId, component_name: component },
          query: { offset, limit: CHUNK },
        },
      }),
    )

  const first = await fetchPage(0)
  const pages = [first]
  const remaining: number[] = []
  for (let off = CHUNK; off < first.total; off += CHUNK) remaining.push(off)

  // ponytail: every page carries every column while the map reads about six of
  // them; needs a `columns` query param on the components endpoint to fix
  // ponytail: simple worker-pool over offsets, ~4 in flight to respect rate limits
  let cursor = 0
  const workers = Array.from({ length: Math.min(MAX_PARALLEL, remaining.length) }, async () => {
    while (cursor < remaining.length) {
      const off = remaining[cursor++]
      pages.push(await fetchPage(off))
    }
  })
  await Promise.all(workers)

  const rows: Row[] = []
  for (const page of pages) {
    page.index.forEach((name, i) => {
      const row: Row = { __name: name }
      page.columns.forEach((c, ci) => {
        row[c] = page.data[i][ci]
      })
      rows.push(row)
    })
  }
  return rows
}

function toNum(v: unknown): number | null {
  const n = typeof v === "number" ? v : Number(v)
  return Number.isFinite(n) ? n : null
}

function capacityOf(row: Row): number {
  for (const col of CAP_COLUMNS) {
    const v = toNum(row[col])
    if (v !== null && v > 0) return v
  }
  return 0
}

/** Flatten registry keyFields into feature properties for the map popover. */
function keyProps(component: string, row: Row): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const f of getComponentSpec(component).keyFields) {
    const v = row[f]
    if (v !== null && v !== undefined && v !== "") out[`kf:${f}`] = v
  }
  return out
}

/**
 * What every feature this module writes carries. Spelling it out keeps the map
 * from casting values back out of `properties` that were put there here. The
 * index signature covers the registry's `kf:*` popover fields, plus the `color`
 * and `icon` the map layers add later.
 */
export interface FeatureProps {
  name: string
  component: string
  /** "" when the row has no usable carrier. */
  carrier: string
  cap?: number
  shape?: MarkerShape
  bus?: string
  offset?: [number, number]
  [extra: string]: unknown
}

type BusCoords = Map<string, [number, number]>

export interface GeodataResult {
  buses: FeatureCollection<Point, FeatureProps>
  edges: FeatureCollection<LineString, FeatureProps>
  injectors: FeatureCollection<Point, FeatureProps>
  /** edge name -> [bus0, bus1] for connected-edge highlighting */
  edgeBuses: Record<string, [string, string]>
  maxCap: number
  bounds: [[number, number], [number, number]] | null
  carriersPresent: string[]
  hasGeo: boolean
}

/** "" for rows with no usable carrier. carriersPresent is derived from the result. */
function carrierOf(row: Row): string {
  const c = row.carrier
  return typeof c === "string" && c !== "" && c !== "nan" ? c : ""
}

/** Buses without a usable position are dropped — there is nowhere to draw them. */
function busCoordinates(busRows: Row[]): BusCoords {
  const coords: BusCoords = new Map()
  for (const row of busRows) {
    const x = toNum(row.x)
    const y = toNum(row.y)
    if (x === null || y === null) continue
    if (x === 0 && y === 0) continue // unset coordinates
    if (Math.abs(x) > 180 || Math.abs(y) > 90) continue
    coords.set(row.__name, [x, y])
  }
  return coords
}

function busFeatures(busRows: Row[], busCoord: BusCoords): Feature<Point, FeatureProps>[] {
  const features: Feature<Point, FeatureProps>[] = []
  for (const row of busRows) {
    const coord = busCoord.get(row.__name)
    if (!coord) continue
    features.push({
      type: "Feature",
      id: row.__name,
      geometry: { type: "Point", coordinates: coord },
      properties: { name: row.__name, component: "Bus", carrier: carrierOf(row), ...keyProps("Bus", row) },
    })
  }
  return features
}

/** Edges span two buses, so the endpoint lookup also yields edgeBuses and maxCap. */
function edgeFeatures(
  edgeLists: readonly (readonly [string, Row[]])[],
  busCoord: BusCoords,
): { features: Feature<LineString, FeatureProps>[]; edgeBuses: Record<string, [string, string]>; maxCap: number } {
  const features: Feature<LineString, FeatureProps>[] = []
  const edgeBuses: Record<string, [string, string]> = {}
  let maxCap = 0
  for (const [component, rows] of edgeLists) {
    const spec = getComponentSpec(component)
    const fromCol = spec.edge?.from ?? "bus0"
    const toCol = spec.edge?.to ?? "bus1"
    for (const row of rows) {
      const from = busCoord.get(String(row[fromCol]))
      const to = busCoord.get(String(row[toCol]))
      if (!from || !to) continue
      const cap = capacityOf(row)
      maxCap = Math.max(maxCap, cap)
      const name = `${component}:${row.__name}`
      edgeBuses[name] = [String(row[fromCol]), String(row[toCol])]
      features.push({
        type: "Feature",
        id: name,
        geometry: { type: "LineString", coordinates: [from, to] },
        properties: {
          name: row.__name,
          component,
          carrier: carrierOf(row),
          cap,
          ...keyProps(component, row),
        },
      })
    }
  }
  return { features, edgeBuses, maxCap }
}

/** Injectors sit on their bus, ring-offset so co-located ones stay distinguishable. */
function injectorFeatures(
  injectorLists: readonly (readonly [string, Row[]])[],
  busCoord: BusCoords,
): Feature<Point, FeatureProps>[] {
  const features: Feature<Point, FeatureProps>[] = []
  const perBusCount = new Map<string, number>()
  for (const [component, rows] of injectorLists) {
    const spec = getComponentSpec(component)
    const shape: MarkerShape = spec.markerShape ?? "diamond"
    for (const row of rows) {
      const bus = String(row[spec.busRef ?? "bus"])
      const coord = busCoord.get(bus)
      if (!coord) continue
      const k = perBusCount.get(bus) ?? 0
      perBusCount.set(bus, k + 1)
      const angle = (k * 2 * Math.PI) / 8 - Math.PI / 2
      const radius = 14 + 8 * Math.floor(k / 8)
      features.push({
        type: "Feature",
        id: `${component}:${row.__name}`,
        geometry: { type: "Point", coordinates: coord },
        properties: {
          name: row.__name,
          component,
          carrier: carrierOf(row),
          shape,
          bus,
          offset: [Math.cos(angle) * radius, Math.sin(angle) * radius],
          ...keyProps(component, row),
        },
      })
    }
  }
  return features
}

function coordBounds(busCoord: BusCoords): GeodataResult["bounds"] {
  if (busCoord.size === 0) return null
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity
  for (const [x, y] of busCoord.values()) {
    minX = Math.min(minX, x)
    minY = Math.min(minY, y)
    maxX = Math.max(maxX, x)
    maxY = Math.max(maxY, y)
  }
  return [
    [minX, minY],
    [maxX, maxY],
  ]
}

export async function buildGeodata(
  networkId: string,
  counts: Record<string, number>,
): Promise<GeodataResult> {
  const has = (c: string) => (counts[c] ?? 0) > 0

  // All three phases fetch concurrently; only the joining below needs busCoord.
  const fetchAll = <T extends string>(components: readonly T[]) =>
    Promise.all(
      components.filter(has).map(async (c) => [c, await fetchComponentRows(networkId, c)] as const),
    )
  const [busRows, edgeLists, injectorLists] = await Promise.all([
    has("Bus") ? fetchComponentRows(networkId, "Bus") : Promise.resolve([]),
    fetchAll(EDGE_COMPONENTS),
    fetchAll(INJECTOR_COMPONENTS),
  ])

  const busCoord = busCoordinates(busRows)
  const buses = busFeatures(busRows, busCoord)
  const { features: edges, edgeBuses, maxCap } = edgeFeatures(edgeLists, busCoord)
  const injectors = injectorFeatures(injectorLists, busCoord)

  return {
    buses: { type: "FeatureCollection", features: buses },
    edges: { type: "FeatureCollection", features: edges },
    injectors: { type: "FeatureCollection", features: injectors },
    edgeBuses,
    maxCap,
    bounds: coordBounds(busCoord),
    carriersPresent: [
      ...new Set([...buses, ...edges, ...injectors].map((f) => f.properties.carrier).filter(Boolean)),
    ].sort(),
    hasGeo: busCoord.size > 0,
  }
}

export function useNetworkGeodata(networkId: string, counts: Record<string, number> | undefined) {
  return useQuery({
    queryKey: ["components", networkId, "geodata", counts],
    queryFn: () => buildGeodata(networkId, counts!),
    enabled: !!counts,
    staleTime: 5 * 60_000,
    gcTime: 10 * 60_000,
  })
}
