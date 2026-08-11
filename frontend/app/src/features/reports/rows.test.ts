import { describe, expect, it } from "vitest"
import { packRows } from "./rows"

const w = (width: number) => ({ width })

describe("packRows", () => {
  it("pairs two halves", () => {
    expect(packRows([w(0.5), w(0.5)])).toEqual([[w(0.5), w(0.5)]])
  })

  it("puts three thirds in one row", () => {
    expect(packRows([w(0.33), w(0.33), w(0.33)])).toEqual([[w(0.33), w(0.33), w(0.33)]])
  })

  it("wraps on overflow", () => {
    expect(packRows([w(0.5), w(0.5), w(0.5)])).toEqual([[w(0.5), w(0.5)], [w(0.5)]])
  })

  it("a full-width item owns its row", () => {
    expect(packRows([w(0.5), w(1), w(0.5)])).toEqual([[w(0.5)], [w(1)], [w(0.5)]])
  })

  it("missing width means full", () => {
    expect(packRows([{}, w(0.5)])).toEqual([[{}], [w(0.5)]])
  })

  it("empty in, empty out", () => {
    expect(packRows([])).toEqual([])
  })
})
