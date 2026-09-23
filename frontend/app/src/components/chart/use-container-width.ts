/**
 * The width of an element in px, tracked through a ResizeObserver and
 * rounded down to `step` so a chart is re-bound only when its column
 * actually changes size, not on every pixel of a drag. `undefined` until
 * the element has been measured once.
 */
import { useCallback, useEffect, useState } from "react"

export function useContainerWidth(step = 40): [(element: HTMLElement | null) => void, number | undefined] {
  const [element, setElement] = useState<HTMLElement | null>(null)
  const [width, setWidth] = useState<number | undefined>(undefined)
  const ref = useCallback((node: HTMLElement | null) => setElement(node), [])

  useEffect(() => {
    if (!element) return
    const measure = () => {
      const measured = Math.floor(element.clientWidth / step) * step
      if (measured > 0) setWidth(measured)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [element, step])

  return [ref, width]
}
