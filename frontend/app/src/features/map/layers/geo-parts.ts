/** Pieces the grid, geometry and capacity-map layer types share. */
import { z } from "zod"
import type { Scene } from "@/components/map"
import type { GeoScale } from "@/features/charts/geo-style"
import { formatQuantity, quantityParts } from "@/features/charts/format"
import type { HoverValue, LayerLegend } from "./presentation"

export const hoverValue = (value: number | null, unit: string | null | undefined): HoverValue =>
  value === null ? { number: "–", unit: "" } : quantityParts(value, unit)

export const emptyScene = (): Scene => ({
  points: [],
  lines: [],
  rasters: [],
  shapes: [],
  hidden: new Set(),
})

export const legendScale = (scale: GeoScale, unit: string | undefined): LayerLegend["scale"] =>
  scale.legend.kind === "bands"
    ? { kind: "bands", pieces: scale.legend.pieces }
    : {
        kind: "ramp",
        gradient: scale.legend.gradient,
        low: formatQuantity(scale.legend.low, unit),
        high: formatQuantity(scale.legend.high, unit),
      }

/** A bbox [west, south, east, north] or a file's extent. */
export const geoWindow = z.union([
  z.tuple([z.number(), z.number(), z.number(), z.number()]),
  z.strictObject({
    file: z.string(),
    property: z.string().nullish(),
    values: z.array(z.string()).nullish(),
  }),
])
