import { useEffect, useRef } from "react"
import { useIsDark } from "@/stores/theme"
import type { PlotlyFigure } from "./data"

export interface PlotlyLib {
  newPlot: (el: HTMLElement, data: unknown[], layout: Record<string, unknown>, config: Record<string, unknown>) => void
  purge: (el: HTMLElement) => void
  Plots: { resize: (el: HTMLElement) => void }
  downloadImage: (el: HTMLElement, opts: Record<string, unknown>) => Promise<string>
}

export default function PlotlyChart({
  figure,
  onInit,
}: {
  figure: PlotlyFigure
  /** The plotted element, for PNG export. Plotly draws into the DOM node itself. */
  onInit?: (el: HTMLElement | null) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const isDark = useIsDark()
  // Read at plot time rather than captured, so a new callback does not re-plot.
  const onInitRef = useRef(onInit)
  onInitRef.current = onInit

  useEffect(() => {
    let cancelled = false
    let plotly: PlotlyLib | null = null
    const el = ref.current
    if (!el) return

    void import("plotly.js-dist-min").then((mod) => {
      if (cancelled || !ref.current) return
      plotly = (mod.default ?? mod) as unknown as PlotlyLib
      const layout = {
        ...figure.layout,
        autosize: true,
        paper_bgcolor: "transparent",
        plot_bgcolor: "transparent",
        font: { color: getComputedStyle(document.documentElement).getPropertyValue("--foreground").trim() },
        margin: { l: 50, r: 20, t: 30, b: 40 },
      }
      plotly.newPlot(el, figure.data, layout, { responsive: true, displaylogo: false })
      onInitRef.current?.(el)
    })

    const observer = new ResizeObserver(() => {
      if (plotly && el) plotly.Plots.resize(el)
    })
    observer.observe(el)

    return () => {
      cancelled = true
      observer.disconnect()
      onInitRef.current?.(null)
      if (plotly && el) plotly.purge(el)
    }
  }, [figure, isDark])

  return <div ref={ref} className="h-full w-full" />
}
