import { describe, expect, it } from "vitest"
import { clear, click, EMPTY, lasso } from "./selection"

describe("click", () => {
  it("without shift replaces the selection with just this location", () => {
    const sel = click(new Set(["a", "b"]), "c", false)
    expect(sel).toEqual(new Set(["c"]))
  })

  it("with shift toggles a location on", () => {
    const sel = click(new Set(["a"]), "b", true)
    expect(sel).toEqual(new Set(["a", "b"]))
  })

  it("with shift toggles a location off", () => {
    const sel = click(new Set(["a", "b"]), "b", true)
    expect(sel).toEqual(new Set(["a"]))
  })

  it("never mutates the set it was given", () => {
    const before = new Set(["a"])
    const snapshot = new Set(before)
    click(before, "b", true)
    expect(before).toEqual(snapshot)
  })
})

describe("lasso", () => {
  it("without shift adds the caught locations", () => {
    const sel = lasso(new Set(["a"]), ["b", "c"], false)
    expect(sel).toEqual(new Set(["a", "b", "c"]))
  })

  it("with shift removes the caught locations instead", () => {
    const sel = lasso(new Set(["a", "b", "c"]), ["b", "c"], true)
    expect(sel).toEqual(new Set(["a"]))
  })

  it("never mutates the set it was given", () => {
    const before = new Set(["a"])
    const snapshot = new Set(before)
    lasso(before, ["b"], false)
    expect(before).toEqual(snapshot)
  })
})

describe("clear", () => {
  it("returns the empty selection", () => {
    expect(clear()).toEqual(new Set())
    expect(clear()).toBe(EMPTY)
  })
})
