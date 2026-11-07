/// <reference types="node" />
/** The chart gallery renderer: draws each committed payload fixture in light and dark, writes SVGs and an `index.html`. Tooling only. */
import { mkdirSync, writeFileSync } from "node:fs"
import path from "node:path"
import { expect, test } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { renderFixtureSvg } from "./ssr"

const MODES = ["light", "dark"] as const
const WIDTH = 900

const modules = import.meta.glob<ChartRenderResponse>("./fixtures/*.json", {
  eager: true,
  import: "default",
})
const cases = Object.entries(modules)
  .map(([file, payload]) => ({ name: path.basename(file, ".json"), payload }))
  .sort((a, b) => a.name.localeCompare(b.name))

const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;")

function indexHtml(): string {
  const cells = cases
    .map(
      ({
        name,
        payload,
      }) => `<section><h2>${escape(name)} <small>${escape(payload.definition.source)} / ${escape(payload.definition.form)}</small></h2>
<div class="pair">${MODES.map((mode) => `<img src="${name}-${mode}.svg" alt="${escape(name)} ${mode}">`).join("")}</div></section>`,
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

test("renders every gallery fixture in light and dark", async () => {
  const output = process.env.GALLERY_OUT
  if (!output) throw new Error("set GALLERY_OUT (where SVGs and index.html go)")
  expect(cases.length).toBeGreaterThan(0)
  mkdirSync(output, { recursive: true })
  for (const { name, payload } of cases) {
    for (const mode of MODES)
      writeFileSync(
        path.join(output, `${name}-${mode}.svg`),
        await renderFixtureSvg(payload, mode, WIDTH),
      )
  }
  writeFileSync(path.join(output, "index.html"), indexHtml())
})
