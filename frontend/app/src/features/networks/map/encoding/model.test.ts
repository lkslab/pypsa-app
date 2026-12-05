import { describe, expect, it } from "vitest"
import type { MapSourcesResponse, SourceEntry } from "@/lib/api/types"
import {
  anyTimeVarying,
  channelLabel,
  channelUnit,
  formatSourceRef,
  NONE,
  pickerGroups,
  pieApplicable,
  resolveChannel,
  resolveFlow,
  splitApplicable,
  type ChannelResolution,
  type SourceRef,
} from "./model"

/** A catalog entry; pass `component` for an attribute entry, omit it for a statistic. */
function entry(
  overrides: Partial<SourceEntry> & { name: string },
  component?: string,
): SourceEntry {
  const merged = {
    unit: null,
    dtype: "numeric" as const,
    signed: false,
    time_varying: false,
    location: "statistic" as const,
    aggregation: null,
    default: null,
    label: null,
    description: null,
    ...overrides,
  }
  return component === undefined
    ? { kind: "statistic", ref: `s:${merged.name}`, ...merged }
    : { kind: "attribute", ref: `a:${component}.${merged.name}`, ...merged }
}

/** A solved catalog, one statistic per group, a Bus attribute, and Line/Link attributes (no Transformer). */
const sources: MapSourcesResponse = {
  statistics: {
    bus: [entry({ name: "supply", label: "Supply", time_varying: true })],
    branch: [entry({ name: "transmission", time_varying: true })],
  },
  attributes: {
    Bus: [entry({ name: "v_nom" }, "Bus")],
    Line: [
      entry({ name: "s_nom" }, "Line"),
      entry({ name: "carrier", dtype: "categorical" }, "Line"),
    ],
    Link: [entry({ name: "p_nom" }, "Link")],
  },
}

describe("source refs", () => {
  const refOf = (res: ChannelResolution) => (res.state === "active" ? res.ref : null)

  it("reads a statistic field", () => {
    expect(refOf(resolveChannel(sources, "width", "s:transmission"))).toEqual({
      kind: "statistic",
      name: "transmission",
    })
  })

  it("reads an attribute field, splitting on the first dot", () => {
    expect(refOf(resolveChannel(sources, "width", "a:Line.s_nom"))).toEqual({
      kind: "attribute",
      component: "Line",
      name: "s_nom",
    })
  })

  it("keeps further dots inside the name", () => {
    const dotted: MapSourcesResponse = {
      ...sources,
      attributes: { ...sources.attributes, Line: [entry({ name: "a.b" }, "Line")] },
    }
    expect(refOf(resolveChannel(dotted, "width", "a:Line.a.b"))).toEqual({
      kind: "attribute",
      component: "Line",
      name: "a.b",
    })
  })

  it("treats the old c: prefix and malformed fields as no ref", () => {
    for (const field of ["c:Line.s_nom", "transmission", "x:flow", "a:NoDot", ""]) {
      expect(resolveChannel(sources, "width", field), field).toEqual({ state: "off" })
    }
  })

  it("formats a ref back into the field the resolver reads", () => {
    const statistic: SourceRef = { kind: "statistic", name: "transmission" }
    const attribute: SourceRef = { kind: "attribute", component: "Line", name: "s_nom" }
    expect(formatSourceRef(statistic)).toBe("s:transmission")
    expect(formatSourceRef(attribute)).toBe("a:Line.s_nom")
    expect(refOf(resolveChannel(sources, "width", formatSourceRef(statistic)))).toEqual(statistic)
    expect(refOf(resolveChannel(sources, "width", formatSourceRef(attribute)))).toEqual(attribute)
  })
})

describe("resolveChannel", () => {
  it("is off while the catalog is loading, never throwing", () => {
    expect(resolveChannel(undefined, "size", "s:supply")).toEqual({ state: "off" })
    expect(resolveChannel(undefined, "width", "")).toEqual({ state: "off" })
  })

  it("resolves a matching Bus attribute to active", () => {
    const res = resolveChannel(sources, "size", "a:Bus.v_nom")
    expect(res.state).toBe("active")
    if (res.state === "active") expect(res.entry.name).toBe("v_nom")
  })

  it("activates a listed statistic", () => {
    expect(resolveChannel(sources, "width", "s:transmission").state).toBe("active")
  })

  it("is off for an unresolvable ref when the channel has no default", () => {
    expect(resolveChannel(sources, "size", "a:Line.s_nom")).toEqual({ state: "off" })
    expect(resolveChannel(sources, "width", "a:Bus.v_nom")).toEqual({ state: "off" })
    expect(resolveChannel(sources, "width", "a:Line.carrier")).toEqual({ state: "off" })
    expect(resolveChannel(sources, "size", "s:no_such_stat")).toEqual({ state: "off" })
  })
})

describe("resolveChannel defaults", () => {
  const capacity = (name: string) => entry({ name, unit: "MW" })
  const solved: MapSourcesResponse = {
    statistics: {
      bus: [capacity("installed_capacity"), capacity("optimal_capacity")],
      branch: [
        capacity("installed_capacity"),
        capacity("optimal_capacity"),
        entry({ name: "transmission", time_varying: true }),
      ],
    },
    attributes: {
      Bus: [entry({ name: "v_nom" }, "Bus")],
      Line: [entry({ name: "s_nom" }, "Line")],
    },
  }
  const unsolved: MapSourcesResponse = {
    statistics: { bus: [capacity("installed_capacity")], branch: [capacity("installed_capacity")] },
    attributes: solved.attributes,
  }
  const nameOf = (res: ChannelResolution) =>
    res.state === "active" ? formatSourceRef(res.ref) : res.state

  it("defaults Size and Width to optimal capacity on a solved network", () => {
    expect(nameOf(resolveChannel(solved, "size", ""))).toBe("s:optimal_capacity")
    expect(nameOf(resolveChannel(solved, "width", ""))).toBe("s:optimal_capacity")
  })

  it("defaults Size to installed and Width to installed capacity on an unsolved network", () => {
    expect(nameOf(resolveChannel(unsolved, "size", ""))).toBe("s:installed_capacity")
    expect(nameOf(resolveChannel(unsolved, "width", ""))).toBe("s:installed_capacity")
  })

  it("resolves an explicit none to off", () => {
    expect(resolveChannel(solved, "size", NONE)).toEqual({ state: "off" })
    expect(resolveChannel(solved, "width", NONE)).toEqual({ state: "off" })
  })

  it("falls back to the default for a stale or malformed ref", () => {
    expect(nameOf(resolveChannel(unsolved, "size", "s:optimal_capacity"))).toBe(
      "s:installed_capacity",
    )
    expect(nameOf(resolveChannel(unsolved, "size", "a:Bus.nope"))).toBe("s:installed_capacity")
    expect(nameOf(resolveChannel(unsolved, "width", "c:Line.s_nom"))).toBe("s:installed_capacity")
  })

  it("keeps an explicit pick over the default", () => {
    expect(nameOf(resolveChannel(solved, "width", "a:Line.s_nom"))).toBe("a:Line.s_nom")
  })

  it("leaves the color channels off by default", () => {
    expect(resolveChannel(solved, "buscolor", "")).toEqual({ state: "off" })
    expect(resolveChannel(solved, "branchcolor", "")).toEqual({ state: "off" })
  })
})

describe("resolveFlow", () => {
  it("is the transmission statistic when on and listed", () => {
    expect(resolveFlow(sources, true)).toMatchObject({
      state: "active",
      ref: { kind: "statistic", name: "transmission" },
    })
  })

  it("is off when switched off or when the catalog has no flow", () => {
    expect(resolveFlow(sources, false)).toEqual({ state: "off" })
    const unsolved: MapSourcesResponse = {
      ...sources,
      statistics: { ...sources.statistics, branch: [] },
    }
    expect(resolveFlow(unsolved, true)).toEqual({ state: "off" })
    expect(resolveFlow(undefined, true)).toEqual({ state: "off" })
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

  it("labels items with the display name, falling back to the entry name", () => {
    const groups = pickerGroups(sources, "size")
    const statistics = groups.find((g) => g.label === "Statistics")
    expect(statistics?.items.find((i) => i.ref.name === "supply")?.label).toBe("Supply")
    const attributes = groups.find((g) => g.label === "Attributes")
    expect(attributes?.items.find((i) => i.ref.name === "v_nom")?.label).toBe("v_nom")
  })

  it("carries the attribute description onto the picker item", () => {
    const described: MapSourcesResponse = {
      statistics: {},
      attributes: { Bus: [entry({ name: "v_nom", description: "Nominal voltage" }, "Bus")] },
    }
    const item = pickerGroups(described, "size")[0].items[0]
    expect(item.description).toBe("Nominal voltage")
  })

  it("returns no groups for an undefined catalog", () => {
    expect(pickerGroups(undefined, "size")).toEqual([])
  })
})

describe("anyTimeVarying", () => {
  it("is true when an active resolution is time-varying", () => {
    const res = resolveChannel(sources, "size", "s:supply")
    expect(anyTimeVarying([res])).toBe(true)
  })

  it("is false when nothing is active", () => {
    expect(anyTimeVarying([{ state: "off" }])).toBe(false)
  })
})

describe("channelLabel / channelUnit", () => {
  it("labels an active resolution with the display name, and returns null otherwise", () => {
    const active = resolveChannel(sources, "size", "s:supply")
    expect(channelLabel(active)).toBe("Supply")
    expect(channelLabel(resolveChannel(sources, "size", "a:Bus.v_nom"))).toBe("v_nom")
    expect(channelLabel({ state: "off" })).toBeNull()
  })

  it("falls back to an empty string unit off, and the entry's unit when set", () => {
    const withUnit = resolveChannel(
      {
        ...sources,
        attributes: { ...sources.attributes, Bus: [entry({ name: "v_nom", unit: "kV" }, "Bus")] },
      },
      "size",
      "a:Bus.v_nom",
    )
    expect(channelUnit(withUnit)).toBe("kV")
    expect(channelUnit({ state: "off" })).toBe("")
  })
})

describe("pieApplicable / splitApplicable", () => {
  it("is pie-applicable only for an active statistic", () => {
    const activeStat = resolveChannel(sources, "size", "s:supply")
    expect(pieApplicable(activeStat)).toBe(true)
    const activeAttribute = resolveChannel(sources, "size", "a:Bus.v_nom")
    expect(pieApplicable(activeAttribute)).toBe(false)
  })

  it("is split-applicable only when active and signed", () => {
    const signedSources: MapSourcesResponse = {
      ...sources,
      attributes: { ...sources.attributes, Bus: [entry({ name: "p", signed: true }, "Bus")] },
    }
    const signedActive = resolveChannel(signedSources, "size", "a:Bus.p")
    expect(splitApplicable(signedActive)).toBe(true)
    const unsignedActive = resolveChannel(sources, "size", "a:Bus.v_nom")
    expect(splitApplicable(unsignedActive)).toBe(false)
  })
})
