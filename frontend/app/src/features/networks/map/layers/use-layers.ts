/** The scene and the legend, each memoised on its own inputs, both empty without a payload so the canvas stays mounted. */
import { useMemo } from "react"
import type { Scene } from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import { EMPTY_GLYPHS, type MapGlyphs } from "../glyphs/glyphs"
import { buildLegend, type Legend } from "./legend"
import { buildScene, type LayerEncoding, type SceneInput } from "./scene"

export type LayersInput = Omit<SceneInput, "geo" | "glyphs"> & {
  geo: MapGeoResponse | null
  glyphs: MapGlyphs | null
  nameFor(carrier: string): string
  hiddenCarriers: ReadonlySet<string>
}

export function useLayers(input: LayersInput): { scene: Scene; legend: Legend } {
  const {
    geo,
    glyphs,
    encoding,
    selection,
    selectedBranch,
    hidden,
    viewBounds,
    colorFor,
    geometry,
    theme,
    nameFor,
    hiddenCarriers,
  } = input
  const { resolutions, scale, grouped, splitActive, mono, busColormap, branchColormap } = encoding

  // Keyed on the fields, not the encoding object, which useEncoding rebuilds every render.
  const layerEncoding = useMemo<LayerEncoding>(
    () => ({ resolutions, scale, grouped, splitActive, mono, busColormap, branchColormap }),
    [resolutions, scale, grouped, splitActive, mono, busColormap, branchColormap],
  )

  const scene = useMemo<Scene>(
    () =>
      geo && glyphs
        ? buildScene({
            geo,
            glyphs,
            encoding: layerEncoding,
            selection,
            selectedBranch,
            hidden,
            viewBounds,
            colorFor,
            geometry,
            theme,
          })
        : { points: [], lines: [], rasters: [], shapes: [], hidden },
    [
      geo,
      glyphs,
      layerEncoding,
      selection,
      selectedBranch,
      hidden,
      viewBounds,
      colorFor,
      geometry,
      theme,
    ],
  )
  const legend = useMemo(
    () =>
      buildLegend({
        glyphs: glyphs ?? EMPTY_GLYPHS,
        encoding: layerEncoding,
        viewBounds,
        colorFor,
        nameFor,
        hiddenCarriers,
      }),
    [glyphs, layerEncoding, viewBounds, colorFor, nameFor, hiddenCarriers],
  )

  return { scene, legend }
}
