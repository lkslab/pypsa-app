import { describe, expect, it } from "vitest"
import { z } from "zod"
import { queryOptions } from "@tanstack/react-query"
import { createRegistry } from "./registry-core"
import { fileSource } from "./source"
import type { LayerType } from "./contract"

const fake: LayerType<{ gain: number; label: string }, number> = {
  id: "fake",
  label: "Fake",
  source: fileSource,
  params: z.strictObject({ gain: z.number().default(2), label: z.string().default("x") }),
  load: (_s, _p, ctx) => queryOptions({ queryKey: ["fake", ctx.projectId], queryFn: () => 1 }),
  build: () => ({
    scene: { kind: "raster" } as never,
    bounds: null,
    legend: null,
    defaultOpacity: 1,
    hover: () => null,
  }),
}

const registry = createRegistry([fake])
const valid = {
  id: "a",
  type: "fake",
  source: { kind: "file", path: "p.nc" },
  params: { gain: 3 },
  visible: true,
}

describe("layer registry", () => {
  it("fills declared defaults", () => {
    expect(registry.defaults("fake")).toEqual({ gain: 2, label: "x" })
    expect(registry.get("fake").id).toBe("fake")
  })

  it("accepts a valid instance", () => {
    expect(registry.parse(valid).params).toEqual({ gain: 3, label: "x" })
  })

  it("rejects bad instances", () => {
    expect(() => registry.parse({ ...valid, params: { gain: 3, extra: 1 } })).toThrow(z.ZodError)
    expect(() => registry.parse({ ...valid, params: { gain: "3" } })).toThrow(z.ZodError)
    expect(() => registry.parse({ ...valid, type: "nope" })).toThrow(z.ZodError)
    expect(() => registry.parse({ ...valid, source: { kind: "network", path: "n" } })).toThrow(
      z.ZodError,
    )
  })

  it("lists one json schema branch per type, strict on params", () => {
    const schema = registry.jsonSchema() as { oneOf?: unknown[] }
    const branches = schema.oneOf as {
      required: string[]
      properties: {
        type: { const: string }
        params: { additionalProperties: unknown; required?: string[] }
      }
    }[]
    expect(branches).toHaveLength(1)
    expect(branches[0].properties.type.const).toBe("fake")
    expect(branches[0].properties.params.additionalProperties).toBe(false)
  })

  it("does not require params that have a default", () => {
    const schema = registry.jsonSchema() as {
      oneOf: { properties: { params: { required?: string[] } } }[]
    }
    const required = schema.oneOf[0].properties.params.required ?? []
    expect(required).not.toContain("gain")
    expect(required).not.toContain("label")
  })

  it("throws on an empty registry", () => {
    expect(() => createRegistry([])).toThrow(/at least one type/)
  })

  it("throws on a duplicate type id", () => {
    expect(() => createRegistry([fake, fake])).toThrow(/fake/)
  })
})
