/** Download the currently plotted Plotly element as a PNG. Plotly is the reports feature's own engine. */
import type { PlotlyLib } from "./PlotlyChart"

const filename = (title: string) =>
  (title.trim() || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")

export async function downloadPlotlyPng(element: HTMLElement, title: string) {
  const mod = await import("plotly.js-dist-min")
  const plotly = (mod.default ?? mod) as unknown as PlotlyLib
  await plotly.downloadImage(element, {
    format: "png",
    scale: 2,
    filename: filename(title),
  })
}
