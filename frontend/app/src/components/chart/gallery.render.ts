/// <reference types="node" />
/** The chart gallery renderer: binds each stored-chart JSON in light and dark, writes SVGs and an `index.html`. Test tooling only. */
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs"
import path from "node:path"
import * as echarts from "echarts"
import "echarts/theme/dark"
import { expect, test } from "vitest"
import { chartStyle } from "@/features/charts"
import type { ChartRenderResponse } from "@/lib/api/client"
import { bindFigure, figureMinWidth, type FigureSpec } from "./figure-spec"
import { overlayGraphSectors } from "./graph-sectors"
import { overlaySankeyReturns } from "./sankey-returns"

const WIDTH = 900
const BACKGROUND = { light: "#ffffff", dark: "#18181b" }
const MODES = ["light", "dark"] as const

/** The slice of the record profile the sheet captions read; every key optional. */
interface GalleryProfile {
  solved?: boolean
  multi_period?: boolean
  periods?: number[]
  snapshot_count?: number
  snapshot_step?: string | null
  bus_count?: number
  countries?: string[]
  sectors?: string[]
  bus_carriers?: { name: string }[]
}

interface GalleryDoc {
  case: string
  source: string
  form: string
  networks: { id: string; name: string }[]
  /** Set by the sweep (one doc per case and corpus record); absent in the flat gallery. */
  slug?: string | null
  profile?: GalleryProfile | null
  error?: { type: string; message: string } | null
  /** Null exactly when `error` is set. */
  spec: FigureSpec | null
}

/** `<case>--<slug>` for a sweep doc, `<case>` for a flat one. */
const fileStem = (doc: GalleryDoc) => (doc.slug ? `${doc.case}--${doc.slug}` : doc.case)

function renderSvg(doc: GalleryDoc, spec: FigureSpec, mode: (typeof MODES)[number]): string {
  const isDark = mode === "dark"
  const chart = { networks: doc.networks, spec } as unknown as Pick<ChartRenderResponse, "networks" | "spec">
  // a figure wider than the sheet's column (a deep flow diagram) is drawn at its own width
  const width = Math.max(WIDTH, figureMinWidth(spec.option))
  const bound = bindFigure(spec, chartStyle(chart, isDark), { width })
  for (const [name, geojson] of Object.entries(bound.maps)) {
    echarts.registerMap(name, geojson as Parameters<typeof echarts.registerMap>[1])
  }
  const instance = echarts.init(null, isDark ? "dark" : undefined, {
    renderer: "svg",
    ssr: true,
    width,
    height: bound.height,
  })
  try {
    instance.setOption({ ...bound.option, animation: false, backgroundColor: BACKGROUND[mode] })
    overlaySankeyReturns(instance)
    overlayGraphSectors(instance)
    return instance.renderToSVGString()
  } finally {
    instance.dispose()
  }
}

const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;")

const pairHtml = (doc: GalleryDoc) =>
  `<div class="pair">${MODES.map((mode) => `<img src="${fileStem(doc)}-${mode}.svg" alt="${escape(fileStem(doc))} ${mode}">`).join("")}</div>`

const STYLE = `body{font:14px system-ui,sans-serif;margin:1.5rem;background:#f4f4f5;color:#18181b}
h2{font-size:1rem;margin:1.5rem 0 .5rem}small{color:#71717a;font-weight:400}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(${WIDTH / 2}px,1fr));gap:1rem}
img{width:100%;height:auto;border:1px solid #d4d4d8;border-radius:6px}`

function page(title: string, body: string, extraStyle = ""): string {
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>${title}</title>
<style>
${STYLE}${extraStyle}
</style></head><body>
<h1>${title}</h1>
${body}
</body></html>
`
}

/** The flat gallery: one section per case. */
function flatHtml(docs: GalleryDoc[]): string {
  const cells = docs
    .map(
      (doc) => `<section><h2>${escape(doc.case)} <small>${escape(doc.source)} / ${escape(doc.form)}</small></h2>
${pairHtml(doc)}</section>`,
    )
    .join("\n")
  return page("Chart gallery", cells)
}

/** One line of record facts under a sweep row, from the profile keys the sheet reads. */
function caption(doc: GalleryDoc): string {
  const p = doc.profile ?? {}
  const parts = [doc.slug ?? ""]
  if (p.solved !== undefined) parts.push(p.solved ? "solved" : "unsolved")
  if (p.bus_count !== undefined) parts.push(`${p.bus_count} buses`)
  if (p.bus_carriers) parts.push(`${p.bus_carriers.length} bus carriers`)
  if (p.sectors?.length) parts.push(p.sectors.join(", "))
  if (p.snapshot_count !== undefined) parts.push(`${p.snapshot_count} snapshots${p.snapshot_step ? ` @ ${p.snapshot_step}` : ""}`)
  if (p.periods && p.periods.length > 1) parts.push(`periods ${p.periods.join(", ")}`)
  return parts.map(escape).join(" · ")
}

/** The sweep sheet: one section per case, one row per corpus record. */
function sweepHtml(docs: GalleryDoc[]): string {
  const byCase = new Map<string, GalleryDoc[]>()
  for (const doc of docs) byCase.set(doc.case, [...(byCase.get(doc.case) ?? []), doc])
  const sections = [...byCase.entries()]
    .map(([name, rows]) => {
      const first = rows[0]
      const body = rows
        .map((doc) => {
          const content = doc.error
            ? `<div class="error"><b>${escape(doc.error.type)}</b> ${escape(doc.error.message)}</div>`
            : pairHtml(doc)
          return `<div class="row"><p class="caption">${caption(doc)}</p>\n${content}</div>`
        })
        .join("\n")
      return `<section><h2>${escape(name)} <small>${escape(first.source)} / ${escape(first.form)}</small></h2>\n${body}</section>`
    })
    .join("\n")
  const extra = `
.row{margin:0 0 1rem}.caption{margin:.25rem 0;color:#52525b}
.error{padding:.75rem 1rem;border:1px solid #fca5a5;border-radius:6px;background:#fef2f2;color:#991b1b}`
  return page("Chart sweep", sections, extra)
}

const indexHtml = (docs: GalleryDoc[]) => (docs.some((doc) => doc.slug) ? sweepHtml(docs) : flatHtml(docs))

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
    if (!doc.spec) continue // a refusal row has no chart to draw
    for (const mode of MODES) writeFileSync(path.join(output, `${fileStem(doc)}-${mode}.svg`), renderSvg(doc, doc.spec, mode))
  }
  writeFileSync(path.join(output, "index.html"), indexHtml(docs))
})
