/**
 * The size a chart slot compiles at: the on-page width in 32 px buckets, or the fullscreen box's width and height.
 */
import { useLayoutEffect, useRef, useState } from "react"

const WIDTH_BUCKET = 32
export const DEFAULT_WIDTH = 720

const bucket = (px: number) => Math.round(px / WIDTH_BUCKET) * WIDTH_BUCKET

export function useSlotWidth() {
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState<number>()
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    setWidth(bucket(el.clientWidth) || DEFAULT_WIDTH)
    const observer = new ResizeObserver(([entry]) => {
      const next = bucket(entry?.contentRect.width ?? 0)
      if (next > 0) setWidth(next)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, width] as const
}

export interface BoxSize {
  width: number
  /** Absent until the box has a height, so a compiler lays out its natural one. */
  height?: number
}

export function useBoxSize() {
  const ref = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState<BoxSize>()
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = (rawWidth: number, rawHeight: number) => {
      const width = Math.round(rawWidth) || DEFAULT_WIDTH
      const height = Math.round(rawHeight) || undefined
      setSize((prev) =>
        prev && prev.width === width && prev.height === height ? prev : { width, height },
      )
    }
    measure(el.clientWidth, el.clientHeight)
    const observer = new ResizeObserver(([entry]) => {
      if (entry) measure(entry.contentRect.width, entry.contentRect.height)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, size] as const
}
