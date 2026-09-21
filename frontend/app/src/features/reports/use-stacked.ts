/**
 * Whether a row is currently stacked — the point below which a row's
 * children stack in source order instead of splitting the width. Mirrors the
 * breakpoint in `index.css` (`.report-doc .ProseMirror
 * [data-type="rowContainer"]`). Shared by `PlotNodeView` and
 * `FigureNodeView`, both of which fold the result into `chartHeight`
 * (`chart-heights.ts`) to size their canvas.
 */
import { useEffect, useState } from "react"

const STACK_QUERY = "(max-width: 640px)"

export function useStacked(): boolean {
  const [stacked, setStacked] = useState(() => window.matchMedia(STACK_QUERY).matches)
  useEffect(() => {
    const mql = window.matchMedia(STACK_QUERY)
    const onChange = () => setStacked(mql.matches)
    onChange()
    mql.addEventListener("change", onChange)
    return () => mql.removeEventListener("change", onChange)
  }, [])
  return stacked
}
