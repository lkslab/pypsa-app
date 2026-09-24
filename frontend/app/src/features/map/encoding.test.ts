import { describe, expect, it } from "vitest"
import type { MapSourcesResponse, SourceEntry } from "@/lib/api/client"
import {
  anyTimeVarying,
  channelLabel,
  channelUnit,
  formatSourceRef,
  parseSourceRef,
  pickerGroups,
  pieApplicable,
  resolveChannel,
  splitApplicable,
  type SourceRef,
} from "./encoding"

function entry(overrides: Partial<SourceEntry> & { name: string }): SourceEntry {
  return {
    unit: null,
    dtype: "numeric",
    signed: false,
    time_varying: false,
    location: "statistic",
    aggregation: null,
    default: null,
    ...overrides,
  }
}

/** A solved catalog, one statistic per group, a Bus attribute, and Line/Link attributes (no Transformer). */
const sources: MapSourcesResponse = {
  statistics: {
    bus: [entry({ name: "energy_balance", time_varying: true })],
    branch: [entry({ name: "flow", time_varying: true })],
  },
  attributes: {
    Bus: [entry({ name: "v_nom" })],
    Line: [entry({ name: "s_nom" }), entry({ name: "carrier", dtype: "categorical" })],
    Link: [entry({ name: "p_nom" })],
  },
}

describe("parseSourceRef / formatSourceRef", () => {
  it("parses a statistic field", () => {
    expect(parseSourceRef("s:flow")).toEqual({ kind: "statistic", name: "flow" })
  })

  it("parses an attribute field, splitting on the first dot", () => {
    expect(parseSourceRef("a:Line.s_nom")).toEqual({ kind: "attribute", component: "Line", name: "s_nom" })
  })

  it("no longer parses the old c: prefix", () => {
    expect(parseSourceRef("c:Line.s_nom")).toBeNull()
  })

  it("keeps further dots inside the name", () => {
    expect(parseSourceRef("a:Line.a.b")).toEqual({ kind: "attribute", component: "Line", name: "a.b" })
  })

  it("rejects malformed fields", () => {
    expect(parseSourceRef("flow")).toBeNull()
    expect(parseSourceRef("x:flow")).toBeNull()
    expect(parseSourceRef("a:NoDot")).toBeNull()
    expect(parseSourceRef("")).toBeNull()
  })

  it("round-trips through formatSourceRef", () => {
    const statistic: SourceRef = { kind: "statistic", name: "flow" }
    const attribute: SourceRef = { kind: "attribute", component: "Line", name: "s_nom" }
    expect(formatSourceRef(statistic)).toBe("s:flow")
    expect(formatSourceRef(attribute)).toBe("a:Line.s_nom")
    expect(parseSourceRef(formatSourceRef(statistic))).toEqual(statistic)
    expect(parseSourceRef(formatSourceRef(attribute))).toEqual(attribute)
  })
})

describe("resolveChannel", () => {
  it("resolves a null ref to off", () => {
    expect(resolveChannel(sources, "size", null)).toEqual({ state: "off" })
  })

  it("resolves any non-null ref to off when the catalog is undefined, never throwing", () => {
    expect(resolveChannel(undefined, "size", { kind: "statistic", name: "energy_balance" })).toEqual({
      state: "off",
    })
    expect(resolveChannel(undefined, "width", { kind: "attribute", component: "Line", name: "s_nom" })).toEqual({
      state: "off",
    })
  })

  it("rejects a Line attribute for a bus channel as off", () => {
    expect(resolveChannel(sources, "size", { kind: "attribute", component: "Line", name: "s_nom" })).toEqual({
      state: "off",
    })
  })

  it("rejects a Bus attribute for a branch channel as off", () => {
    expect(resolveChannel(sources, "width", { kind: "attribute", component: "Bus", name: "v_nom" })).toEqual({
      state: "off",
    })
  })

  it("resolves a matching Bus attribute to active", () => {
    const ref: SourceRef = { kind: "attribute", component: "Bus", name: "v_nom" }
    const res = resolveChannel(sources, "size", ref)
    expect(res.state).toBe("active")
    if (res.state === "active") expect(res.entry.name).toBe("v_nom")
  })

  it("rejects a categorical attribute as off, since the picker never offers one", () => {
    expect(resolveChannel(sources, "width", { kind: "attribute", component: "Line", name: "carrier" })).toEqual({
      state: "off",
    })
  })

  it("resolves a statistic missing from the catalog as off", () => {
    expect(resolveChannel(sources, "size", { kind: "statistic", name: "no_such_stat" })).toEqual({
      state: "off",
    })
  })

  it("activates a listed statistic", () => {
    const ref: SourceRef = { kind: "statistic", name: "flow" }
    expect(resolveChannel(sources, "flow", ref).state).toBe("active")
  })
})

describe("pickerGroups", () => {
  it("orders Statistics then Attributes for a bus channel", () => {
    const groups = pickerGroups(sources, "size")
    expect(groups.map((g) => g.label)).toEqual(["Statistics", "Attributes"])
  })

  it("drops categorical entries", () => {
    const groups = pickerGroups(sources, "width")
    const lineGroup = groups.find((g) => g.label === "Line attributes")
    expect(lineGroup?.items.map((i) => i.ref.name)).toEqual(["s_nom"])
  })

  it("groups branch attributes one group per present component, skipping absent ones", () => {
    const groups = pickerGroups(sources, "width")
    expect(groups.map((g) => g.label)).toEqual(["Statistics", "Line attributes", "Link attributes"])
  })

  it("labels items with the humanized entry name", () => {
    const groups = pickerGroups(sources, "size")
    const attributes = groups.find((g) => g.label === "Attributes")
    expect(attributes?.items.find((i) => i.ref.name === "v_nom")?.label).toBe("V Nom")
  })

  it("returns no groups for an undefined catalog", () => {
    expect(pickerGroups(undefined, "size")).toEqual([])
  })
})

describe("anyTimeVarying", () => {
  it("is true when an active resolution is time-varying", () => {
    const res = resolveChannel(sources, "size", { kind: "statistic", name: "energy_balance" })
    expect(anyTimeVarying([res])).toBe(true)
  })

  it("is false when nothing is active", () => {
    expect(anyTimeVarying([{ state: "off" }])).toBe(false)
  })
})

describe("channelLabel / channelUnit", () => {
  it("labels an active resolution with the humanized entry name, and returns null otherwise", () => {
    const active = resolveChannel(sources, "size", { kind: "attribute", component: "Bus", name: "v_nom" })
    expect(channelLabel(active)).toBe("V Nom")
    expect(channelLabel({ state: "off" })).toBeNull()
  })

  it("falls back to an empty string unit off, and the entry's unit when set", () => {
    const withUnit = resolveChannel(
      { ...sources, attributes: { ...sources.attributes, Bus: [entry({ name: "v_nom", unit: "kV" })] } },
      "size",
      { kind: "attribute", component: "Bus", name: "v_nom" },
    )
    expect(channelUnit(withUnit)).toBe("kV")
    expect(channelUnit({ state: "off" })).toBe("")
  })
})

describe("pieApplicable / splitApplicable", () => {
  it("is pie-applicable only for an active statistic", () => {
    const activeStat = resolveChannel(sources, "size", { kind: "statistic", name: "energy_balance" })
    expect(pieApplicable(activeStat)).toBe(true)
    const activeAttribute = resolveChannel(sources, "size", { kind: "attribute", component: "Bus", name: "v_nom" })
    expect(pieApplicable(activeAttribute)).toBe(false)
  })

  it("is split-applicable only when active and signed", () => {
    const signedSources: MapSourcesResponse = {
      ...sources,
      attributes: { ...sources.attributes, Bus: [entry({ name: "p", signed: true })] },
    }
    const signedActive = resolveChannel(signedSources, "size", { kind: "attribute", component: "Bus", name: "p" })
    expect(splitApplicable(signedActive)).toBe(true)
    const unsignedActive = resolveChannel(sources, "size", { kind: "attribute", component: "Bus", name: "v_nom" })
    expect(splitApplicable(unsignedActive)).toBe(false)
  })
})
