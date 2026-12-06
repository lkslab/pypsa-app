import type { Scene } from "@/components/map"

/** `scene` with `alpha` on every raster, shape and point; the pixel buffers are shared. */
export function withOpacity(scene: Scene, alpha: number): Scene {
  return {
    ...scene,
    rasters: scene.rasters.map((raster) => ({ ...raster, alpha })),
    shapes: scene.shapes.map((shape) => ({ ...shape, alpha })),
    points: scene.points.map((point) => ({ ...point, alpha })),
  }
}
