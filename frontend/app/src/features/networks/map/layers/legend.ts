/** The layer stage's legend half, sharing the ladder domain and colour scales with the scene so the two never drift. */

import {
  legendReferences,
  MAX_RADIUS_PX,
  MAX_WIDTH_PX,
  type LegendReferences,
} from "@/components/map"
import { channelLabel, channelUnit } from "../encoding/model"
import { colorScales, sizeDomain, type SceneInput } from "./scene"

export interface LegendEntry {
  carrier: string
  name: string
  /** The carrier's CSS colour, for the swatch. */
  color: string
  hidden: boolean
}

export interface LegendColorbar {
  label: string
  unit: string
  min: number
  max: number
  gradient: string
}

export interface Legend {
  title: string
  busUnit: string
  branchUnit: string
  branchLabel: string | null
  branchColorLabel: string | null
  branchColorUnit: string
  flowUnit: string
  entries: LegendEntry[]
  references: LegendReferences
  colorbars: LegendColorbar[]
  /** The reference circles are split halves. */
  split: boolean
  /** The reference cell's reserved radius, the largest the map draws at the legend's clamped scale. */
  maxRadiusPx: number
  hasContent: boolean
}

export type LegendInput = Pick<SceneInput, "glyphs" | "encoding" | "viewBounds" | "colorFor"> & {
  nameFor(carrier: string): string
  /** Carriers toggled off in the legend; they stay listed, flagged. */
  hiddenCarriers: ReadonlySet<string>
}

/** The label of the empty carrier key, which a component without a carrier leaves behind. */
const NO_CARRIER_LABEL = "No carrier"

/** A carrier's legend label: its nice name, else its key, else the fixed label for the empty key. */
function entryLabel(carrier: string, nameFor: (carrier: string) => string): string {
  return nameFor(carrier) || carrier || NO_CARRIER_LABEL
}

/** The legend's glyph scale is clamped to [0.5, 1], since a larger card outgrows its cell and below half the labels collide. */
function legendScaleOf(scale: number): number {
  return Math.min(Math.max(scale, 0.5), 1)
}

export function buildLegend(input: LegendInput): Legend {
  const { glyphs, encoding, viewBounds, colorFor, nameFor, hiddenCarriers } = input
  const { resolutions, scale, grouped, splitActive } = encoding

  // Swatches only once the glyph is grouped by carrier; a mono or off size draws no breakdown to key them to.
  const entries: LegendEntry[] = grouped
    ? glyphs.carriers.map((carrier) => ({
        carrier,
        name: entryLabel(carrier, nameFor),
        color: colorFor(carrier),
        hidden: hiddenCarriers.has(carrier),
      }))
    : []

  // Capping by (legendScale / scale)^2 picks references whose map-scale radii fit the cell, both being sqrt-scaled.
  const legendScale = legendScaleOf(scale)
  const cap = (legendScale / scale) ** 2
  const { maxTotal, maxBranch } = sizeDomain(glyphs, viewBounds)
  const refs = legendReferences(
    maxTotal * cap,
    MAX_RADIUS_PX * legendScale,
    maxBranch * cap,
    MAX_WIDTH_PX * legendScale,
  )
  const references: LegendReferences = {
    circles: resolutions.size.state === "active" ? refs.circles : [],
    line: resolutions.width.state === "active" ? refs.line : null,
  }

  const scales = colorScales(glyphs, encoding)
  const colorbars: LegendColorbar[] = []
  if (scales.bus) {
    const { min, max, gradient } = scales.bus
    colorbars.push({
      label: channelLabel(resolutions.buscolor) ?? "",
      unit: channelUnit(resolutions.buscolor),
      min,
      max,
      gradient,
    })
  }
  if (scales.branch) {
    const { min, max, gradient } = scales.branch
    colorbars.push({
      label: channelLabel(resolutions.branchcolor) ?? "",
      unit: channelUnit(resolutions.branchcolor),
      min,
      max,
      gradient,
    })
  }

  return {
    title: channelLabel(resolutions.size) ?? "",
    busUnit: channelUnit(resolutions.size),
    branchUnit: channelUnit(resolutions.width),
    branchLabel: channelLabel(resolutions.width),
    branchColorLabel: channelLabel(resolutions.branchcolor),
    branchColorUnit: channelUnit(resolutions.branchcolor),
    flowUnit: channelUnit(resolutions.flow),
    entries,
    references,
    colorbars,
    split: splitActive,
    maxRadiusPx: MAX_RADIUS_PX * legendScale,
    hasContent:
      entries.length > 0 ||
      references.circles.length > 0 ||
      references.line !== null ||
      colorbars.length > 0,
  }
}
