/**
 * Everything derived from the geo payload and the channel tables that
 * deck.gl and the legend draw: bus glyphs, branch and flow values, the
 * by-value colour scales, the built deck.gl layers, and the legend's title,
 * units, entries, reference values and colorbars.
 */
import { useMemo } from "react"
import type { Layer } from "@deck.gl/core"
import type { MapGeoResponse } from "@/lib/api/client"
import { colorScale } from "./color-scale"
import { channelLabel, channelUnit } from "./encoding"
import { legendReferences, maxVisibleTotal, MAX_RADIUS_PX, MAX_WIDTH_PX } from "./glyphs"
import { buildBaseLayers, buildGlyphLayers, composeLayers, maxAbs } from "./layers"
import type { LegendColorbar } from "./legend"
import { branchValues, busColorValues, busGlyphs, glyphCarriers, glyphSize, type BusGlyph } from "./model"
import type { MapMode } from "./selection"
import type { MapEncoding } from "./use-map-encoding"
import type { Maplibre } from "./use-maplibre"
import type { MapTables } from "./use-map-tables"
import type { MapSelection } from "./use-map-selection"

export interface MapLayers {
  glyphs: BusGlyph[]
  branchVals: (number | null)[]
  hoverBranchVals: (number | null)[] | null
  branchColorVals: (number | null)[] | null
  flowVals: (number | null)[] | null
  layers: Layer[]
  legend: {
    title: string
    busUnit: string
    branchUnit: string
    branchLabel: string | null
    branchColorLabel: string | null
    branchColorUnit: string
    flowUnit: string
    entries: { carrier: string; name: string; color: string; hidden: boolean }[]
    references: ReturnType<typeof legendReferences>
    colorbars: LegendColorbar[]
    scale: number
    hasContent: boolean
  }
}

export function useMapLayers(args: {
  geo: MapGeoResponse | undefined
  tables: MapTables
  encoding: MapEncoding
  selection: Pick<MapSelection, "selection" | "selectedBranch" | "hidden" | "hiddenCarriers">
  mode: MapMode
  pathGeometry: boolean
  zoom: number
  viewBounds: Maplibre["viewBounds"]
  mapGeneration: number // a recreated map gets freshly built deck layers
  isDark: boolean
  colorFor(c: string): string
  nameFor(c: string): string
}): MapLayers {
  const { geo, tables, encoding, selection, mode, pathGeometry, zoom, viewBounds, mapGeneration, isDark, colorFor, nameFor } = args
  const { busTable, busColorTable, branchTable, branchColorTable, flowTable } = tables
  const { resolutions, scale, grouped, mono, splitActive, busColormap, branchColormap } = encoding
  const { selection: sel, selectedBranch, hidden, hiddenCarriers } = selection

  const glyphs = useMemo(
    () => (geo ? busGlyphs(geo, busTable, hiddenCarriers, { split: splitActive, grouped }) : []),
    [geo, busTable, hiddenCarriers, splitActive, grouped],
  )
  const branchVals = useMemo(() => (geo ? branchValues(geo, branchTable) : []), [geo, branchTable])
  // null when the flow channel is off - hover/inspector/layers all read the
  // null-ness to decide whether to draw or mention a flow at all, distinct
  // from a present-but-null per-edge value.
  const flowVals = useMemo(() => {
    if (resolutions.flow.state !== "active" || !geo) return null
    return branchValues(geo, flowTable)
  }, [resolutions.flow, geo, flowTable])
  // Hover-only view of branchVals, null when the width channel is off,
  // mirroring flowVals above, so hover never renders a bogus width dash for
  // an unbound channel. Layers/legend below still draw every edge at its
  // baseline width off the always-populated branchVals.
  const hoverBranchVals = useMemo(
    () => (resolutions.width.state === "active" ? branchVals : null),
    [resolutions.width, branchVals],
  )

  // By-value color, null-when-off like flowVals above - a bus's net signed
  // sum, an edge's own value, each run through its own colormap's domain.
  const busColorVals = useMemo(
    () => (resolutions.buscolor.state === "active" && geo ? busColorValues(geo, busColorTable) : null),
    [resolutions.buscolor, geo, busColorTable],
  )
  const branchColorVals = useMemo(
    () => (resolutions.branchcolor.state === "active" && geo ? branchValues(geo, branchColorTable) : null),
    [resolutions.branchcolor, geo, branchColorTable],
  )
  const busColorScale = useMemo(
    () => (busColorVals ? colorScale(busColorVals, busColormap) : null),
    [busColorVals, busColormap],
  )
  const branchColorScale = useMemo(
    () => (branchColorVals ? colorScale(branchColorVals, branchColormap) : null),
    [branchColorVals, branchColormap],
  )
  const busColorRgb = useMemo(
    () => (busColorVals && busColorScale ? busColorVals.map((v) => (v === null ? null : busColorScale.rgb(v))) : null),
    [busColorVals, busColorScale],
  )
  const edgeColorRgb = useMemo(
    () =>
      branchColorVals && branchColorScale
        ? branchColorVals.map((v) => (v === null ? null : branchColorScale.rgb(v)))
        : null,
    [branchColorVals, branchColorScale],
  )

  const maxTotal = useMemo(
    () => maxVisibleTotal(glyphs.map((g) => ({ x: g.x, y: g.y, total: glyphSize(g) })), viewBounds),
    [glyphs, viewBounds],
  )
  // Edge width is a magnitude source - a signed value's width uses |value|
  // unconditionally, scaled against the largest magnitude in view. Shares
  // layers.ts's own maxAbs so the map and the legend's magnitude scale never
  // drift apart.
  const maxBranchValue = useMemo(() => maxAbs(branchVals), [branchVals])

  // The base memo deliberately omits zoom from its deps, so edges, dots and
  // the selection ring keep their data identity through a zoom gesture and
  // only the glyph memo rebuilds per 0.1 step. Both key on mapGeneration: no
  // layers before a map exists, and fresh instances for each recreated one.
  const baseLayers = useMemo(
    () =>
      geo && mapGeneration > 0
        ? buildBaseLayers({
            geo,
            glyphs,
            branchValues: branchVals,
            maxTotal,
            scale,
            selection: sel,
            selectedBranch,
            hidden,
            dim: mode === "lasso",
            colorFor,
            isDark,
            busColorRgb,
            edgeColorRgb,
            pathGeometry,
          })
        : null,
    [
      geo,
      glyphs,
      branchVals,
      maxTotal,
      scale,
      sel,
      selectedBranch,
      hidden,
      mode,
      colorFor,
      isDark,
      busColorRgb,
      edgeColorRgb,
      pathGeometry,
      mapGeneration,
    ],
  )
  const glyphLayers = useMemo(
    () =>
      geo && mapGeneration > 0
        ? buildGlyphLayers({
            geo,
            glyphs,
            maxTotal,
            scale,
            zoom,
            selection: sel,
            selectedBranch,
            hidden,
            dim: mode === "lasso",
            colorFor,
            isDark,
            split: splitActive,
            flowValues: flowVals,
            mono,
            busColorRgb,
            edgeColorRgb,
          })
        : null,
    [
      geo,
      glyphs,
      maxTotal,
      scale,
      zoom,
      sel,
      selectedBranch,
      hidden,
      mode,
      colorFor,
      isDark,
      splitActive,
      flowVals,
      mono,
      busColorRgb,
      edgeColorRgb,
      mapGeneration,
    ],
  )
  const layers = useMemo(
    () => (baseLayers && glyphLayers ? composeLayers(baseLayers, glyphLayers) : []),
    [baseLayers, glyphLayers],
  )

  // The catalog is the unit source - an off channel has no unit.
  const busUnit = channelUnit(resolutions.size)
  const branchUnit = channelUnit(resolutions.width)
  const flowUnit = channelUnit(resolutions.flow)

  const legendTitle = channelLabel(resolutions.size) ?? ""
  // Carrier entries only make sense once the glyph is actually grouped by
  // carrier (an active statistic with pies on) - a mono or off size draws no
  // per-carrier breakdown to key a swatch list to.
  const legendEntries = useMemo(
    () =>
      grouped
        ? glyphCarriers(busTable).map((c) => ({
            carrier: c,
            name: nameFor(c),
            color: colorFor(c),
            hidden: hiddenCarriers.has(c),
          }))
        : [],
    [grouped, busTable, hiddenCarriers, nameFor, colorFor],
  )
  // The legend cell clamps the glyph scale to [0.5, 1], since a larger card
  // outgrows its fixed reference cell and below half scale the two reference
  // labels collide. The drawn sizes stay true to the map, capping the max
  // totals by (legendScale/scale)^2 picks reference values whose map-scale
  // radii fit the cell, since both encodings are sqrt-scaled.
  const legendScale = Math.min(Math.max(scale, 0.5), 1)
  const legendCap = (legendScale / scale) ** 2
  const legendRefs = useMemo(() => {
    const refs = legendReferences(
      maxTotal * legendCap,
      maxBranchValue * legendCap,
      MAX_RADIUS_PX * legendScale,
      MAX_WIDTH_PX * legendScale,
    )
    return {
      circles: resolutions.size.state === "active" ? refs.circles : [],
      line: resolutions.width.state === "active" ? refs.line : null,
    }
  }, [maxTotal, maxBranchValue, legendCap, legendScale, resolutions.size, resolutions.width])

  const colorbars = useMemo(() => {
    const bars: LegendColorbar[] = []
    if (resolutions.buscolor.state === "active" && busColorScale) {
      bars.push({
        label: channelLabel(resolutions.buscolor) ?? "",
        unit: channelUnit(resolutions.buscolor),
        min: busColorScale.min,
        max: busColorScale.max,
        gradient: busColorScale.gradient,
      })
    }
    if (resolutions.branchcolor.state === "active" && branchColorScale) {
      bars.push({
        label: channelLabel(resolutions.branchcolor) ?? "",
        unit: channelUnit(resolutions.branchcolor),
        min: branchColorScale.min,
        max: branchColorScale.max,
        gradient: branchColorScale.gradient,
      })
    }
    return bars
  }, [resolutions.buscolor, busColorScale, resolutions.branchcolor, branchColorScale])
  const hasLegendContent =
    legendEntries.length > 0 || legendRefs.circles.length > 0 || legendRefs.line !== null || colorbars.length > 0

  return {
    glyphs,
    branchVals,
    hoverBranchVals,
    branchColorVals,
    flowVals,
    layers,
    legend: {
      title: legendTitle,
      busUnit,
      branchUnit,
      branchLabel: channelLabel(resolutions.width),
      branchColorLabel: channelLabel(resolutions.branchcolor),
      branchColorUnit: channelUnit(resolutions.branchcolor),
      flowUnit,
      entries: legendEntries,
      references: legendRefs,
      colorbars,
      scale: legendScale,
      hasContent: hasLegendContent,
    },
  }
}
