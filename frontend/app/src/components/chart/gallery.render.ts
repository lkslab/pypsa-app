/// <reference types="node" />
/** The chart gallery renderer: binds each stored-chart JSON in light and dark, writes SVGs and an `index.html`. Test tooling only. */
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs"
import path from "node:path"
import { expect, test } from "vitest"
import { docState, fileStem, type GalleryDoc, indexHtml, MODES, renderSvg } from "./gallery.sheet"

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
    if (docState(doc) !== "drawn" || !doc.spec) continue // a skipped or refused row has no chart to draw
    for (const mode of MODES) writeFileSync(path.join(output, `${fileStem(doc)}-${mode}.svg`), renderSvg(doc, doc.spec, mode))
  }
  writeFileSync(path.join(output, "index.html"), indexHtml(docs))
})
