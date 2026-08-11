import { describe, expect, it } from "vitest"
import { buildFilterQ } from "./queries"

const parse = (q: string | undefined) => (q === undefined ? undefined : JSON.parse(q))

describe("buildFilterQ", () => {
  it("is undefined when nothing is filtered", () => {
    expect(buildFilterQ("", {})).toBeUndefined()
    expect(buildFilterQ("   ", { status: [] })).toBeUndefined()
  })

  it("emits a bare node for a single condition", () => {
    expect(parse(buildFilterQ(" coal ", {}))).toEqual({ type: "text", value: "coal" })
    expect(parse(buildFilterQ("", { status: ["ok"] }))).toEqual({
      type: "in",
      field: "status",
      values: ["ok"],
    })
  })

  it("ands search and facets together", () => {
    expect(parse(buildFilterQ("coal", { status: ["ok", "failed"], backend: [] }))).toEqual({
      type: "and",
      children: [
        { type: "text", value: "coal" },
        { type: "in", field: "status", values: ["ok", "failed"] },
      ],
    })
  })
})
