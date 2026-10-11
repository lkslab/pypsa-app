/// <reference types="node" />
/**
 * The chart gallery renderer: binds every stored-chart JSON a backend run wrote
 * (`CHART_GALLERY_DIR` in tests/charts/test_gallery.py) in light and dark, the
 * way the app does, draws it with ECharts server-side rendering and writes
 * `<case>-{light,dark}.svg` plus an `index.html` grid. Run it through
 * `npm run gallery`, which points GALLERY_IN at the JSON dir and GALLERY_OUT
 * at the output dir. Test-time tooling only, never part of the app bundle.
 */
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs"
import path from "node:path"
import * as echarts from "echarts"
import "echarts/theme/dark"
import { expect, test } from "vitest"
import { chartStyle } from "@/features/charts"
import type { ChartResponse } from "@/lib/api/client"
import { bindFigure, type FigureSpec } from "./figure-spec"

const WIDTH = 900
const BACKGROUND = { light: "#ffffff", dark: "#18181b" }
const MODES = ["light", "dark"] as const

interface GalleryDoc {
  case: string
  recipe: string
  networks: { id: string; name: string }[]
  spec: FigureSpec
}

function renderSvg(doc: GalleryDoc, mode: (typeof MODES)[number]): string {
  const isDark = mode === "dark"
  const chart = { networks: doc.networks, spec: doc.spec } as unknown as Pick<ChartResponse, "networks" | "spec">
  const bound = bindFigure(doc.spec, chartStyle(chart, isDark), { width: WIDTH })
  for (const [name, geojson] of Object.entries(bound.maps)) {
    echarts.registerMap(name, geojson as Parameters<typeof echarts.registerMap>[1])
  }
  const instance = echarts.init(null, isDark ? "dark" : undefined, {
    renderer: "svg",
    ssr: true,
    width: WIDTH,
    height: bound.height,
  })
  try {
    instance.setOption({ ...bound.option, animation: false, backgroundColor: BACKGROUND[mode] })
    return instance.renderToSVGString()
  } finally {
    instance.dispose()
  }
}

const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;")

function indexHtml(docs: GalleryDoc[]): string {
  const cells = docs
    .map(
      (doc) => `<section><h2>${escape(doc.case)} <small>${escape(doc.recipe)}</small></h2>
<div class="pair">${MODES.map((mode) => `<img src="${doc.case}-${mode}.svg" alt="${escape(doc.case)} ${mode}">`).join("")}</div></section>`,
    )
    .join("\n")
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Chart gallery</title>
<style>
body{font:14px system-ui,sans-serif;margin:1.5rem;background:#f4f4f5;color:#18181b}
h2{font-size:1rem;margin:1.5rem 0 .5rem}small{color:#71717a;font-weight:400}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(${WIDTH / 2}px,1fr));gap:1rem}
img{width:100%;height:auto;border:1px solid #d4d4d8;border-radius:6px}
</style></head><body>
<h1>Chart gallery</h1>
${cells}
</body></html>
`
}

test("renders every gallery case in light and dark", () => {
  const input = process.env.GALLERY_IN
  const output = process.env.GALLERY_OUT
  if (!input || !output) throw new Error("set GALLERY_IN (the spec JSON dir) and GALLERY_OUT (where SVGs and index.html go)")
  const files = readdirSync(input)
    .filter((file) => file.endsWith(".json"))
    .sort()
  expect(files.length).toBeGreaterThan(0)
  mkdirSync(output, { recursive: true })
  const docs = files.map((file) => JSON.parse(readFileSync(path.join(input, file), "utf8")) as GalleryDoc)
  for (const doc of docs) {
    for (const mode of MODES) writeFileSync(path.join(output, `${doc.case}-${mode}.svg`), renderSvg(doc, mode))
  }
  writeFileSync(path.join(output, "index.html"), indexHtml(docs))
})
