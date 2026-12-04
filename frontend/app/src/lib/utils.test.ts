import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

import { cn, Z_LEVELS } from "./utils"

const INDEX_CSS = join(dirname(fileURLToPath(import.meta.url)), "..", "index.css")

describe("cn() z-index scale", () => {
  it("keeps the higher named level", () => {
    expect(cn("z-raised", "z-overlay")).toBe("z-overlay")
  })

  it("lets a named level replace a numeric z", () => {
    expect(cn("z-10", "z-sticky")).toBe("z-sticky")
  })

  it("matches the @utility z-* blocks in index.css", () => {
    const css = readFileSync(INDEX_CSS, "utf8")
    const names = [...css.matchAll(/@utility z-(\w+)/g)].map((m) => m[1])
    expect(new Set(names)).toEqual(new Set(Z_LEVELS))
    for (const name of names) {
      expect(cn("z-50", `z-${name}`)).toBe(`z-${name}`)
    }
  })
})
