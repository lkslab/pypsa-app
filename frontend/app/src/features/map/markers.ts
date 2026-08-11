import { isMarkerShape, type MarkerShape } from "@/lib/registry/components"

const SIZE = 24
const RATIO = 2

/** Rasterize a colored marker shape for use with map.addImage(). */
export function markerImage(shape: MarkerShape, color: string, stroke: string): ImageData {
  const px = SIZE * RATIO
  const canvas = document.createElement("canvas")
  canvas.width = px
  canvas.height = px
  const ctx = canvas.getContext("2d")!
  ctx.scale(RATIO, RATIO)
  ctx.lineWidth = 1.5
  ctx.strokeStyle = stroke
  ctx.fillStyle = color

  const c = SIZE / 2
  const r = SIZE / 2 - 3
  ctx.beginPath()
  switch (shape) {
    case "circle":
      ctx.arc(c, c, r, 0, Math.PI * 2)
      break
    case "triangle-up":
      ctx.moveTo(c, c - r)
      ctx.lineTo(c + r * 0.9, c + r * 0.7)
      ctx.lineTo(c - r * 0.9, c + r * 0.7)
      ctx.closePath()
      break
    case "triangle-down":
      ctx.moveTo(c, c + r)
      ctx.lineTo(c + r * 0.9, c - r * 0.7)
      ctx.lineTo(c - r * 0.9, c - r * 0.7)
      ctx.closePath()
      break
    case "square":
      ctx.rect(c - r * 0.8, c - r * 0.8, r * 1.6, r * 1.6)
      break
    case "diamond":
      ctx.moveTo(c, c - r)
      ctx.lineTo(c + r * 0.85, c)
      ctx.lineTo(c, c + r)
      ctx.lineTo(c - r * 0.85, c)
      ctx.closePath()
      break
  }
  ctx.fill()
  ctx.stroke()
  return ctx.getImageData(0, 0, px, px)
}

/** Image id encoding shape+color so styleimagemissing can regenerate it. */
export function markerImageId(shape: MarkerShape, color: string): string {
  return `marker|${shape}|${color}`
}

/**
 * The inverse of markerImageId. maplibre hands us every missing image id it
 * meets, ours or not, so an id that does not decode to a known shape must come
 * back null — asserting it would rasterize an empty path and draw a blank marker.
 */
export function parseMarkerImageId(id: string): { shape: MarkerShape; color: string } | null {
  const [prefix, shape, color] = id.split("|")
  if (prefix !== "marker" || !isMarkerShape(shape) || !color) return null
  return { shape, color }
}
