/** The attention store flags a slot when new entries land off screen. */
import { beforeEach, describe, expect, it } from "vitest"
import {
  clearUnseen,
  markUnseen,
  observe,
  resetAttention,
  retain,
  show,
  unseenLabels,
  useAttention,
} from "./attention"

const unseen = (tab: string) => useAttention.getState().unseen[tab] ?? []

beforeEach(resetAttention)

describe("attention store", () => {
  it("marks and clears a slot", () => {
    markUnseen("t", "results")
    expect(unseen("t")).toEqual(["results"])
    clearUnseen("t", "results")
    expect(unseen("t")).toEqual([])
  })

  it("takes the first observation as the baseline, flags a later new id", () => {
    observe("t", "results", ["a"])
    expect(unseen("t")).toEqual([])
    observe("t", "results", ["a"])
    expect(unseen("t")).toEqual([])
    observe("t", "results", ["a", "b"])
    expect(unseen("t")).toEqual(["results"])
    clearUnseen("t", "results")
    observe("t", "results", ["a", "b"])
    expect(unseen("t")).toEqual([])
  })

  it("does not flag twice and keeps the array stable", () => {
    observe("t", "results", ["a"])
    observe("t", "results", ["a", "b"])
    const before = unseen("t")
    observe("t", "results", ["a", "b", "c"])
    expect(unseen("t")).toBe(before)
  })

  it("suppresses flags while the slot is shown", () => {
    const hide = show("t", "results")
    observe("t", "results", ["a"])
    observe("t", "results", ["a", "b"])
    markUnseen("t", "results")
    expect(unseen("t")).toEqual([])
    hide()
    markUnseen("t", "results")
    expect(unseen("t")).toEqual(["results"])
  })

  it("clears the flag on show", () => {
    markUnseen("t", "results")
    show("t", "results")
    expect(unseen("t")).toEqual([])
  })

  it("stays visible until every mount hides, and hide is idempotent", () => {
    const h1 = show("t", "results")
    const h2 = show("t", "results")
    h1()
    h1()
    markUnseen("t", "results")
    expect(unseen("t")).toEqual([])
    h2()
    markUnseen("t", "results")
    expect(unseen("t")).toEqual(["results"])
  })

  it("retain drops flags and baselines of closed keys", () => {
    observe("a", "results", ["x"])
    observe("b", "results", ["x"])
    markUnseen("a", "results")
    markUnseen("b", "results")
    retain(["a"])
    expect(unseen("a")).toEqual(["results"])
    expect(unseen("b")).toEqual([])
    observe("b", "results", ["x", "y"])
    expect(unseen("b")).toEqual([])
  })
})

describe("unseenLabels", () => {
  it("resolves labels through the kind's sections and skips undeclared ones", () => {
    const desc = { kind: "network", projectId: "p", path: "a.nc" } as const
    expect(unseenLabels(desc, ["results", "map"])).toEqual(["New results"])
  })
})
