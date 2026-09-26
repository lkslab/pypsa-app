#!/usr/bin/env node
// Renders every figure of the assistant's gallery to images, no browser
// session and no running app: `scripts/dump_gallery.py` writes the rows as
// JSON, this script binds each variant through the real `bindFigure` (the
// same static carrier style a chat without a focused network gets), renders
// it with ECharts' server-side SVG renderer in the light and the dark theme,
// wraps each SVG in a page with the app's background and asks headless
// Chrome for a PNG, then writes a contact sheet. `make render-gallery` runs
// both steps; the output lands under frontend/screenshots/gallery/.
//
// Node 24's type stripping imports the app's TypeScript modules directly.
// The dark theme must be imported with its `.js` extension here (Vite
// resolves the bare path in the browser, node's export map does not), and
// `animation: false` keeps zrender's loop from holding the process open.

import { execFileSync } from "node:child_process"
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import path from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

import * as echarts from "echarts"
import "echarts/theme/dark.js"

import { bindFigure } from "../src/components/chart/figure-spec.ts"
import { HOUSE_DEFAULTS } from "../src/components/chart/house-style.ts"
import { layoutOption } from "../src/components/chart/layout.ts"
import { hashColor, staticStyle } from "../src/lib/registry/style.ts"

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url))
const DEFAULT_INPUT = path.resolve(SCRIPT_DIR, "../../screenshots/gallery.json")
const DEFAULT_OUTPUT = path.resolve(SCRIPT_DIR, "../../screenshots/gallery")
// The chat column's usable width, what a card gets in a session.
const WIDTH = 720
const BACKGROUND = { light: "#ffffff", dark: "#191919" }
const CHROME = process.env.CHROME ?? "google-chrome"
// `--window-size` is the outer window in the new headless mode, browser
// chrome included, so the page viewport is shorter by this much; the
// window is grown by it and the PNG cropped back to the chart afterwards.
const CHROME_UI_HEIGHT = 88

const [inputArg, outputArg] = process.argv.slice(2)
const input = inputArg ? path.resolve(inputArg) : DEFAULT_INPUT
const outDir = outputArg ? path.resolve(outputArg) : DEFAULT_OUTPUT
// A renamed variant would otherwise leave its old images in the sheet.
rmSync(outDir, { recursive: true, force: true })
mkdirSync(outDir, { recursive: true })

const style = {
  colorFor: (name) => staticStyle(name)?.color ?? hashColor(name),
  nameFor: (name) => staticStyle(name)?.niceName ?? name,
}

const slug = (text) =>
  text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")

const escape = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")

function renderSvg(bound, theme) {
  for (const [name, geojson] of Object.entries(bound.maps)) {
    if (!echarts.getMap(name)) echarts.registerMap(name, geojson)
  }
  const chart = echarts.init(null, theme === "dark" ? "dark" : null, {
    renderer: "svg",
    ssr: true,
    width: WIDTH,
    height: bound.height,
  })
  try {
    chart.setOption({ ...HOUSE_DEFAULTS, animation: false, ...layoutOption(bound.option) }, true)
    return chart.renderToSVGString()
  } finally {
    chart.dispose()
  }
}

function page(body, theme, height) {
  const color = theme === "dark" ? "#e5e5e5" : "#171717"
  return (
    `<!doctype html><html><head><meta charset="utf-8"><style>` +
    `html,body{margin:0;background:${BACKGROUND[theme]};color:${color};` +
    `font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;font-size:12px}` +
    `.tile{width:${WIDTH}px;height:${height}px;display:flex;align-items:center;justify-content:center;text-align:center;padding:0 40px;box-sizing:border-box}` +
    `</style></head><body>${body}</body></html>`
  )
}

function screenshot(htmlPath, pngPath, height) {
  execFileSync(
    CHROME,
    [
      "--headless=new",
      `--screenshot=${pngPath}`,
      `--window-size=${WIDTH},${height + CHROME_UI_HEIGHT}`,
      "--hide-scrollbars",
      "--force-device-scale-factor=2",
      pathToFileURL(htmlPath).href,
    ],
    { stdio: ["ignore", "ignore", "ignore"] },
  )
}

const rows = JSON.parse(readFileSync(input, "utf8"))
const sheet = []
let count = 0
for (const row of rows) {
  const tiles = []
  for (const variant of row.variants) {
    const base = `${slug(row.name)}--${slug(variant.label)}`
    let bound = null
    let failure = variant.error ?? null
    if (variant.spec) {
      try {
        bound = bindFigure(variant.spec, style, { width: WIDTH })
      } catch (error) {
        failure = `bind: ${error instanceof Error ? error.message : String(error)}`
      }
    }
    const height = bound?.height ?? 300
    const cells = []
    for (const theme of ["light", "dark"]) {
      const htmlPath = path.join(outDir, `${base}--${theme}.html`)
      const pngPath = path.join(outDir, `${base}--${theme}.png`)
      let body
      if (bound) {
        try {
          const svg = renderSvg(bound, theme)
          writeFileSync(path.join(outDir, `${base}--${theme}.svg`), svg)
          body = svg
        } catch (error) {
          failure = `render: ${error instanceof Error ? error.message : String(error)}`
          body = `<div class="tile">${escape(failure)}</div>`
        }
      } else {
        body = `<div class="tile">${escape(failure ?? "no spec")}</div>`
      }
      writeFileSync(htmlPath, page(body, theme, height))
      screenshot(htmlPath, pngPath, height)
      writeFileSync(pngPath.replace(/\.png$/, ".height"), String(height * 2))
      cells.push(`<img src="${path.basename(pngPath)}" width="${WIDTH / 2}" height="${height / 2}">`)
      count += 1
    }
    tiles.push(
      `<figure><figcaption><b>${escape(variant.label)}</b> — ${escape(variant.quirk)}` +
        (failure ? `<br><i>${escape(failure)}</i>` : "") +
        `</figcaption>${cells.join("")}</figure>`,
    )
    process.stderr.write(`${base}${failure ? ` (${failure.slice(0, 60)})` : ""}\n`)
  }
  sheet.push(`<h2>${escape(row.name)}</h2><p>${escape(row.description)}</p>${tiles.join("")}`)
}
writeFileSync(
  path.join(outDir, "index.html"),
  `<!doctype html><html><head><meta charset="utf-8"><title>Figure gallery</title><style>` +
    `body{font-family:system-ui,sans-serif;margin:24px;background:#f4f4f4}figure{margin:0 0 24px;display:flex;flex-wrap:wrap;gap:8px}` +
    `figcaption{width:100%;font-size:13px;margin-bottom:4px}img{border:1px solid #ccc}h2{margin-top:32px}` +
    `</style></head><body>${sheet.join("")}</body></html>`,
)
// Crop the browser-chrome band off every PNG, in one python call over the
// app's own environment (Pillow rides in with pypsa's plotting stack).
execFileSync(
  "uv",
  [
    "run",
    "--no-sync",
    "python",
    "-c",
    [
      "import sys, pathlib",
      "from PIL import Image",
      "out = pathlib.Path(sys.argv[1])",
      "for png in sorted(out.glob('*.png')):",
      "    im = Image.open(png)",
      "    h = int(png.with_suffix('.height').read_text())",
      "    if im.height > h: im.crop((0, 0, im.width, h)).save(png)",
      "    png.with_suffix('.height').unlink()",
    ].join("\n"),
    outDir,
  ],
  { stdio: ["ignore", "ignore", "inherit"], cwd: path.resolve(SCRIPT_DIR, "../../..") },
)
process.stderr.write(`${count} images -> ${outDir}\n`)
