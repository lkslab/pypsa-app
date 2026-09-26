#!/usr/bin/env node
// Captures a running instance's pages as PNGs for the verify skill
// (.claude/skills/verify/SKILL.md): each path in the light and the dark
// scheme, the viewport plus every ECharts chart and map canvas on it as its
// own crop, at device scale 2 so a crop is sharp enough to judge. Console
// errors and warnings and every 4xx/5xx response land in report.json beside
// the images. Drives the system Chrome, so `npm ci` in e2e/ is the only
// setup (PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 skips Playwright's own).
//
//   node e2e/verify/capture.mjs --base http://127.0.0.1:8010 --out <dir> \
//     /projects/<id> /projects/<id>/networks/<nid>
//
// A path may carry a label as `label=/path`; it names the files.

import { mkdirSync, writeFileSync } from "node:fs"
import path from "node:path"
import { chromium } from "@playwright/test"

const args = process.argv.slice(2)
const opt = (name, fallback) => {
  const i = args.indexOf(name)
  if (i === -1) return fallback
  const [value] = args.splice(i, 2).slice(1)
  return value
}
const base = opt("--base", "http://127.0.0.1:8010").replace(/\/$/, "")
const outDir = path.resolve(opt("--out", "frontend/screenshots/verify"))
const settle = Number(opt("--settle", "2500"))
const schemes = opt("--schemes", "light,dark").split(",")
const width = Number(opt("--width", "1440"))
const height = Number(opt("--height", "900"))
if (args.length === 0) {
  console.error("usage: capture.mjs [--base URL] [--out DIR] [--schemes light,dark] path ...")
  process.exit(2)
}

const slug = (text) =>
  text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "root"
const targets = args.map((arg) => {
  const [label, route] = arg.includes("=") ? arg.split(/=(.*)/s) : [slug(arg), arg]
  return { label, route }
})

mkdirSync(outDir, { recursive: true })
const browser = await chromium.launch({ channel: "chrome", args: ["--use-angle=swiftshader"] })
const report = []

for (const scheme of schemes) {
  const context = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 2,
    colorScheme: scheme,
  })
  await context.addInitScript(() => {
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })
  for (const { label, route } of targets) {
    const page = await context.newPage()
    const entry = { label, route, scheme, console: [], failed: [], files: [] }
    page.on("console", (msg) => {
      if (msg.type() === "error" || msg.type() === "warning")
        entry.console.push(`${msg.type()}: ${msg.text()}`)
    })
    page.on("pageerror", (err) => entry.console.push(`pageerror: ${err.message}`))
    page.on("response", (res) => {
      if (res.status() >= 400) entry.failed.push(`${res.status()} ${res.request().method()} ${res.url()}`)
    })
    await page.goto(base + route, { waitUntil: "networkidle" })
    await page.waitForTimeout(settle)

    const stem = `${label}-${scheme}`
    const full = path.join(outDir, `${stem}.png`)
    await page.screenshot({ path: full })
    entry.files.push(full)

    const crops = page.locator("[_echarts_instance_], canvas.maplibregl-canvas")
    const count = await crops.count()
    for (let i = 0; i < count; i++) {
      const crop = crops.nth(i)
      if (!(await crop.isVisible())) continue
      const file = path.join(outDir, `${stem}-chart${i + 1}.png`)
      await crop.scrollIntoViewIfNeeded()
      await page.waitForTimeout(400)
      await crop.screenshot({ path: file })
      entry.files.push(file)
    }
    report.push(entry)
    await page.close()
  }
  await context.close()
}
await browser.close()

writeFileSync(path.join(outDir, "report.json"), JSON.stringify(report, null, 2))
for (const e of report) {
  console.log(`${e.label} [${e.scheme}]: ${e.files.length} png, ${e.console.length} console, ${e.failed.length} failed`)
}
console.log(`-> ${outDir}`)
