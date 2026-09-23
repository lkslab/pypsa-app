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
    needs_results: false,
    location: "statistic",
    aggregation: null,
    default: null,
    ...overrides,
  }
}

/** A catalog with results present, one statistic per group, a Bus column, and Line/Link columns (no Transformer). */
const sources: MapSourcesResponse = {
  has_results: true,
  statistics: {
    bus: [entry({ name: "energy_balance", needs_results: true, time_varying: true })],
    branch: [entry({ name: "flow", needs_results: true, time_varying: true })],
  },
  columns: {
    Bus: [entry({ name: "v_nom" })],
    Line: [entry({ name: "s_nom" }), entry({ name: "carrier", dtype: "categorical" })],
    Link: [entry({ name: "p_nom" })],
  },
}

const noResults: MapSourcesResponse = { ...sources, has_results: false }

describe("parseSourceRef / formatSourceRef", () => {
  it("parses a statistic field", () => {
    expect(parseSourceRef("s:flow")).toEqual({ kind: "statistic", name: "flow" })
  })

  it("parses a column field, splitting on the first dot", () => {
    expect(parseSourceRef("c:Line.s_nom")).toEqual({ kind: "column", component: "Line", name: "s_nom" })
  })

  it("keeps further dots inside the name", () => {
    expect(parseSourceRef("c:Line.a.b")).toEqual({ kind: "column", component: "Line", name: "a.b" })
  })

  it("rejects malformed fields", () => {
    expect(parseSourceRef("flow")).toBeNull()
    expect(parseSourceRef("x:flow")).toBeNull()
    expect(parseSourceRef("c:NoDot")).toBeNull()
    expect(parseSourceRef("")).toBeNull()
  })

  it("round-trips through formatSourceRef", () => {
    const statistic: SourceRef = { kind: "statistic", name: "flow" }
    const column: SourceRef = { kind: "column", component: "Line", name: "s_nom" }
    expect(formatSourceRef(statistic)).toBe("s:flow")
    expect(formatSourceRef(column)).toBe("c:Line.s_nom")
    expect(parseSourceRef(formatSourceRef(statistic))).toEqual(statistic)
    expect(parseSourceRef(formatSourceRef(column))).toEqual(column)
  })
})

describe("resolveChannel", () => {
  it("resolves a null ref to off", () => {
    expect(resolveChannel(sources, "size", null)).toEqual({ state: "off" })
  })

  it("resolves any non-null ref to unknown when the catalog is undefined, never throwing", () => {
    expect(resolveChannel(undefined, "size", { kind: "statistic", name: "energy_balance" })).toEqual({
      state: "unknown",
    })
    expect(resolveChannel(undefined, "width", { kind: "column", component: "Line", name: "s_nom" })).toEqual({
      state: "unknown",
    })
  })

  it("rejects a Line column for a bus channel as unknown", () => {
    expect(resolveChannel(sources, "size", { kind: "column", component: "Line", name: "s_nom" })).toEqual({
      state: "unknown",
    })
  })

  it("rejects a Bus column for a branch channel as unknown", () => {
    expect(resolveChannel(sources, "width", { kind: "column", component: "Bus", name: "v_nom" })).toEqual({
      state: "unknown",
    })
  })

  it("resolves a matching Bus column to active", () => {
    const ref: SourceRef = { kind: "column", component: "Bus", name: "v_nom" }
    const res = resolveChannel(sources, "size", ref)
    expect(res.state).toBe("active")
    if (res.state === "active") expect(res.entry.name).toBe("v_nom")
  })

  it("rejects a categorical column as unknown, since the picker never offers one", () => {
    expect(resolveChannel(sources, "width", { kind: "column", component: "Line", name: "carrier" })).toEqual({
      state: "unknown",
    })
  })

  it("resolves a statistic missing from the catalog as unknown", () => {
    expect(resolveChannel(sources, "size", { kind: "statistic", name: "no_such_stat" })).toEqual({
      state: "unknown",
    })
  })

  it("locks a results-needing statistic when the network has no results", () => {
    const ref: SourceRef = { kind: "statistic", name: "flow" }
    const res = resolveChannel(noResults, "flow", ref)
    expect(res.state).toBe("locked")
    if (res.state === "locked") expect(res.entry.name).toBe("flow")
  })

  it("activates a results-needing statistic once results exist", () => {
    const ref: SourceRef = { kind: "statistic", name: "flow" }
    expect(resolveChannel(sources, "flow", ref).state).toBe("active")
  })
})

describe("pickerGroups", () => {
  it("orders Statistics then Columns for a bus channel", () => {
    const groups = pickerGroups(sources, "size")
    expect(groups.map((g) => g.label)).toEqual(["Statistics", "Columns"])
  })

  it("drops categorical entries", () => {
    const groups = pickerGroups(sources, "width")
    const lineGroup = groups.find((g) => g.label === "Line columns")
    expect(lineGroup?.items.map((i) => i.ref.name)).toEqual(["s_nom"])
  })

  it("groups branch columns one group per present component, skipping absent ones", () => {
    const groups = pickerGroups(sources, "width")
    expect(groups.map((g) => g.label)).toEqual(["Statistics", "Line columns", "Link columns"])
  })

  it("labels items with the humanized entry name", () => {
    const groups = pickerGroups(sources, "size")
    const columns = groups.find((g) => g.label === "Columns")
    expect(columns?.items.find((i) => i.ref.name === "v_nom")?.label).toBe("V Nom")
  })

  it("returns no groups for an undefined catalog", () => {
    expect(pickerGroups(undefined, "size")).toEqual([])
  })
})

describe("anyTimeVarying", () => {
  it("is true when a locked resolution is time-varying (a chosen-not-resolved energy_balance still docks the strip)", () => {
    const res = resolveChannel(noResults, "size", { kind: "statistic", name: "energy_balance" })
    expect(res.state).toBe("locked")
    expect(anyTimeVarying([res])).toBe(true)
  })

  it("is false when nothing is locked or active", () => {
    expect(anyTimeVarying([{ state: "off" }, { state: "unknown" }])).toBe(false)
  })
})

describe("channelLabel / channelUnit", () => {
  it("labels an active resolution with the humanized entry name, and returns null otherwise", () => {
    const active = resolveChannel(sources, "size", { kind: "column", component: "Bus", name: "v_nom" })
    expect(channelLabel(active)).toBe("V Nom")
    expect(channelLabel({ state: "off" })).toBeNull()
    expect(channelLabel({ state: "unknown" })).toBeNull()
  })

  it("falls back to an empty string unit off/unknown, and the entry's unit when set", () => {
    const withUnit = resolveChannel(
      { ...sources, columns: { ...sources.columns, Bus: [entry({ name: "v_nom", unit: "kV" })] } },
      "size",
      { kind: "column", component: "Bus", name: "v_nom" },
    )
    expect(channelUnit(withUnit)).toBe("kV")
    expect(channelUnit({ state: "off" })).toBe("")
    expect(channelUnit({ state: "unknown" })).toBe("")
  })
})

describe("pieApplicable / splitApplicable", () => {
  it("is pie-applicable only for an active statistic", () => {
    const activeStat = resolveChannel(sources, "size", { kind: "statistic", name: "energy_balance" })
    expect(pieApplicable(activeStat)).toBe(true)
    const activeColumn = resolveChannel(sources, "size", { kind: "column", component: "Bus", name: "v_nom" })
    expect(pieApplicable(activeColumn)).toBe(false)
  })

  it("is split-applicable only when active and signed", () => {
    const signedSources: MapSourcesResponse = {
      ...sources,
      columns: { ...sources.columns, Bus: [entry({ name: "p", signed: true })] },
    }
    const signedActive = resolveChannel(signedSources, "size", { kind: "column", component: "Bus", name: "p" })
    expect(splitApplicable(signedActive)).toBe(true)
    const unsignedActive = resolveChannel(sources, "size", { kind: "column", component: "Bus", name: "v_nom" })
    expect(splitApplicable(unsignedActive)).toBe(false)
  })
})
