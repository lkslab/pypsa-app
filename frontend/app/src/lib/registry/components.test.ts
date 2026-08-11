/**
 * These three decide what the tables, the inspector and the outline actually
 * show. Each has a contract stated only in a docstring: unknown columns sweep
 * into "Other", unknown component names sort last, and components_count is an
 * untyped bag that has to be coerced exactly once.
 */
import { describe, expect, it } from "vitest"
import {
  componentCounts,
  getComponentSpec,
  groupFields,
  orderComponents,
  type ComponentSpec,
} from "./components"

describe("getComponentSpec", () => {
  it("returns the registered spec for a known component", () => {
    expect(getComponentSpec("Bus").label).toBe("Buses")
  })

  it("falls back to a usable spec for a component this build has never heard of", () => {
    const spec = getComponentSpec("Flywheel")
    expect(spec).toMatchObject({ name: "Flywheel", label: "Flywheel", markerShape: null })
    expect(spec.fieldGroups).toEqual({})
    expect(spec.keyFields).toEqual([])
  })
})

describe("groupFields", () => {
  const spec = {
    fieldGroups: { Topology: ["bus0", "bus1"], Capacity: ["p_nom", "p_max"] },
  } as unknown as ComponentSpec

  it("keeps only the columns actually present", () => {
    expect(groupFields(spec, ["bus0", "p_nom"])).toEqual([
      ["Topology", ["bus0"]],
      ["Capacity", ["p_nom"]],
    ])
  })

  it("omits a group with nothing present", () => {
    expect(groupFields(spec, ["bus0", "bus1"])).toEqual([["Topology", ["bus0", "bus1"]]])
  })

  it("sweeps ungrouped columns into Other, last", () => {
    const groups = groupFields(spec, ["bus0", "carrier", "v_nom"])
    expect(groups).toEqual([
      ["Topology", ["bus0"]],
      ["Other", ["carrier", "v_nom"]],
    ])
  })

  it("returns nothing for no columns", () => {
    expect(groupFields(spec, [])).toEqual([])
  })

  it("does not repeat a column that a group already claimed", () => {
    const all = groupFields(spec, ["bus0", "bus1", "p_nom", "extra"]).flatMap(([, f]) => f)
    expect(all).toEqual([...new Set(all)])
  })
})

describe("orderComponents", () => {
  it("puts known components in registry order regardless of input order", () => {
    expect(orderComponents(["Generator", "Bus"])).toEqual(["Bus", "Generator"])
  })

  it("appends unknown components after the known ones, alphabetically", () => {
    expect(orderComponents(["Zeta", "Bus", "Alpha"])).toEqual(["Bus", "Alpha", "Zeta"])
  })

  it("sorts an all-unknown list alphabetically", () => {
    expect(orderComponents(["Zeta", "Alpha", "Mu"])).toEqual(["Alpha", "Mu", "Zeta"])
  })

  it("does not mutate its argument", () => {
    const input = ["Generator", "Bus"]
    orderComponents(input)
    expect(input).toEqual(["Generator", "Bus"])
  })
})

describe("componentCounts", () => {
  it("distinguishes 'not loaded yet' from 'no components'", () => {
    expect(componentCounts(undefined)).toBeUndefined()
    expect(componentCounts(null)).toBeUndefined()
    expect(componentCounts({})).toEqual({})
  })

  it("coerces the schema's unknown values to numbers", () => {
    expect(componentCounts({ Bus: 3, Line: "7" })).toEqual({ Bus: 3, Line: 7 })
  })

  it("reads an uncountable value as zero rather than NaN", () => {
    expect(componentCounts({ Bus: null, Line: "many" })).toEqual({ Bus: 0, Line: 0 })
  })
})
