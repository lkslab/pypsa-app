/**
 * The chart gallery's pure half: binds a stored-chart doc in light and dark to
 * an SVG string and lays the docs out as the flat gallery or the sweep sheet.
 * `gallery.render.ts` does the file work around it. Test tooling only.
 */
import * as echarts from "echarts"
import "echarts/theme/dark"
import { chartStyle } from "@/features/charts"
import type { ChartRenderResponse } from "@/lib/api/client"
import { bindFigure, figureMinWidth, type FigureSpec } from "./figure-spec"
import { overlayGraphSectors } from "./graph-sectors"
import { overlaySankeyReturns } from "./sankey-returns"

export const WIDTH = 900
const BACKGROUND = { light: "#ffffff", dark: "#18181b" }
export const MODES = ["light", "dark"] as const
export type Mode = (typeof MODES)[number]

/** The slice of the record profile the sheet captions read; every key optional. */
export interface GalleryProfile {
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

export interface GalleryDoc {
  case: string
  source: string
  form: string
  networks: { id: string; name: string }[]
  /** Set by the sweep (one doc per case and corpus record); absent in the flat gallery. */
  slug?: string | null
  profile?: GalleryProfile | null
  /** Set by the catalogue sweep: which #412 plot the case is. */
  plot?: { number: number; name: string } | null
  /** The definition the catalogue chose for the record, when it drew one. */
  definition?: unknown
  /** Why the plot does not apply to the record (a grey row); null when it does. */
  skipped?: string | null
  /** A source's refusal (a red row). */
  error?: { type: string; message: string } | null
  /** Null exactly when `skipped` or `error` is set. */
  spec: FigureSpec | null
}

export type DocState = "drawn" | "skipped" | "error"

/** What a row shows; a doc with no spec, no reason and no error is a bug, shown red. */
export function docState(doc: GalleryDoc): DocState {
  if (doc.spec) return "drawn"
  if (doc.skipped) return "skipped"
  return "error"
}

/** `<case>--<slug>` for a sweep doc, `<case>` for a flat one. */
export const fileStem = (doc: GalleryDoc) => (doc.slug ? `${doc.case}--${doc.slug}` : doc.case)

export function renderSvg(doc: GalleryDoc, spec: FigureSpec, mode: Mode): string {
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

export const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;")

/** This build's stamp on every image link: a rebuilt sheet reloads its drawings, not the browser's copies. */
const BUILD = Date.now().toString(36)

const pairHtml = (doc: GalleryDoc) =>
  `<div class="pair">${MODES.map((mode) => `<img src="${fileStem(doc)}-${mode}.svg?v=${BUILD}" alt="${escape(fileStem(doc))} ${mode}">`).join("")}</div>`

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
export function flatHtml(docs: GalleryDoc[]): string {
  const cells = docs
    .map(
      (doc) => `<section><h2>${escape(doc.case)} <small>${escape(doc.source)} / ${escape(doc.form)}</small></h2>
${pairHtml(doc)}</section>`,
    )
    .join("\n")
  return page("Chart gallery", cells)
}

/** One line of record facts under a sweep row, from the profile keys the sheet reads. */
export function caption(doc: GalleryDoc): string {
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

/** A sweep section: the catalogue plot a case is, or the case itself for an untagged one. */
export interface SheetGroup {
  key: string
  number: number
  name: string
  docs: GalleryDoc[]
}

/** The docs grouped per plot, numbered plots first in order, untagged cases alphabetically after; records by slug. */
export function groupByPlot(docs: GalleryDoc[]): SheetGroup[] {
  const groups = new Map<string, SheetGroup>()
  for (const doc of docs) {
    const number = doc.plot?.number ?? Number.POSITIVE_INFINITY
    const name = doc.plot?.name ?? doc.case
    const key = doc.plot ? `plot-${number}` : `case-${doc.case}`
    const group = groups.get(key) ?? { key, number, name, docs: [] }
    group.docs.push(doc)
    groups.set(key, group)
  }
  const out = [...groups.values()].sort((a, b) => a.number - b.number || a.name.localeCompare(b.name))
  for (const group of out) group.docs.sort((a, b) => (a.slug ?? "").localeCompare(b.slug ?? ""))
  return out
}

const counts = (docs: GalleryDoc[]) => {
  const n = { drawn: 0, skipped: 0, error: 0 }
  for (const doc of docs) n[docState(doc)] += 1
  return n
}

const countsText = (docs: GalleryDoc[]) => {
  const n = counts(docs)
  return `${n.drawn} drawn · ${n.skipped} not applicable · ${n.error} refused`
}

function errorText(doc: GalleryDoc): string {
  return doc.error ? `${doc.error.type}: ${doc.error.message}` : "no spec, no skipped reason, no error"
}

function rowHtml(doc: GalleryDoc): string {
  const state = docState(doc)
  const content =
    state === "drawn"
      ? pairHtml(doc)
      : state === "skipped"
        ? `<p class="skip">not applicable: ${escape(doc.skipped ?? "")}</p>`
        : `<div class="error"><b>${escape(doc.error?.type ?? "missing")}</b> ${escape(doc.error?.message ?? errorText(doc))}</div>`
  return `<div class="row" id="${escape(fileStem(doc))}"><p class="caption">${caption(doc)}</p>\n${content}</div>`
}

function headerHtml(group: SheetGroup): string {
  const first = group.docs[0]
  const label = Number.isFinite(group.number) ? `${group.number} · ${escape(group.name)}` : escape(group.name)
  const kind = Number.isFinite(group.number) ? `${escape(first.case)} · ` : ""
  return `<h2 id="${escape(group.key)}">${label} <small>${kind}${escape(first.source)} / ${escape(first.form)}</small> <span class="counts">${countsText(group.docs)}</span></h2>`
}

/** The plot × record matrix at the top of the sheet: a glyph per cell linking to its row, the reason on hover. */
export function summaryTable(groups: SheetGroup[]): string {
  const slugs = [...new Set(groups.flatMap((g) => g.docs.map((d) => d.slug ?? "")))].sort()
  const glyph = { drawn: "✓", skipped: "–", error: "✗" }
  const cls = { drawn: "ok", skipped: "skip", error: "err" }
  const head = `<tr><th></th>${slugs.map((s) => `<th><span>${escape(s)}</span></th>`).join("")}<th>counts</th></tr>`
  const rows = groups.map((group) => {
    const bySlug = new Map(group.docs.map((d) => [d.slug ?? "", d]))
    const label = Number.isFinite(group.number) ? `${group.number} ${escape(group.name)}` : escape(group.name)
    const cells = slugs.map((slug) => {
      const doc = bySlug.get(slug)
      if (!doc) return "<td></td>"
      const state = docState(doc)
      const title = state === "drawn" ? "drawn" : state === "skipped" ? (doc.skipped ?? "") : errorText(doc)
      return `<td><a href="#${escape(fileStem(doc))}" class="${cls[state]}" title="${escape(title)}">${glyph[state]}</a></td>`
    })
    return `<tr><th><a href="#${escape(group.key)}">${label}</a></th>${cells.join("")}<td class="counts">${countsText(group.docs)}</td></tr>`
  })
  const perRecord = slugs.map((slug) => {
    const docs = groups.flatMap((g) => g.docs.filter((d) => (d.slug ?? "") === slug))
    const n = counts(docs)
    return `<td class="counts">${n.drawn}/${n.skipped}/${n.error}</td>`
  })
  const foot = `<tr><th>drawn / n.a. / refused</th>${perRecord.join("")}<td></td></tr>`
  return `<table class="matrix">${head}\n${rows.join("\n")}\n${foot}</table>`
}

/** The sweep sheet: one section per plot (or untagged case), one row per corpus record. */
export function sweepHtml(docs: GalleryDoc[]): string {
  const groups = groupByPlot(docs)
  const sections = groups
    .map((group) => `<section>${headerHtml(group)}\n${group.docs.map(rowHtml).join("\n")}</section>`)
    .join("\n")
  const extra = `
.row{margin:0 0 1rem}.caption{margin:.25rem 0;color:#52525b}
.counts{color:#71717a;font-weight:400;font-size:.85em}
.skip{color:#71717a;border-left:3px solid #d4d4d8;padding:.25rem .75rem;margin:.25rem 0}
.error{padding:.75rem 1rem;border:1px solid #fca5a5;border-radius:6px;background:#fef2f2;color:#991b1b}
.matrix{border-collapse:collapse;font-size:.85em;margin:0 0 1.5rem}.matrix th,.matrix td{border:1px solid #e4e4e7;padding:.2rem .45rem;text-align:left}
.matrix thead th span,.matrix tr:first-child th span{writing-mode:vertical-rl;transform:rotate(180deg);display:inline-block;max-height:12em}
.matrix td a{display:block;text-align:center;text-decoration:none;font-weight:600}
.ok{color:#15803d}.skip{color:#a1a1aa}.err{color:#b91c1c}`
  return page("Chart sweep", `${summaryTable(groups)}\n${sections}`, extra)
}

export const indexHtml = (docs: GalleryDoc[]) => (docs.some((doc) => doc.slug) ? sweepHtml(docs) : flatHtml(docs))
