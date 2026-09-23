import { describe, expect, it } from "vitest"
import type { MapFramesResponse, MapFrameSteps, MapSnapshotsResponse, SourceValuesResponse } from "@/lib/api/client"
import {
  ALL,
  axisOf,
  bucketLabel,
  bucketStarts,
  densityText,
  formatSelection,
  frameIndex,
  frameTables,
  frameValues,
  medianSpacingHours,
  offeredSteps,
  parseSelection,
  requestFor,
  tickLayout,
  type Axis,
} from "./time"

const HOUR = 60 * 60 * 1000

/** A datetime MapSnapshotsResponse of `count` snapshots, `stepHours` apart, starting at `startIso`. */
function snapshotsResponse(startIso: string, count: number, stepHours: number): MapSnapshotsResponse {
  const startMs = Date.parse(startIso)
  const snapshots = Array.from({ length: count }, (_, i) => new Date(startMs + i * stepHours * HOUR).toISOString())
  const endMs = startMs + count * stepHours * HOUR
  return {
    datetime: true,
    horizon: { start: startIso, end: new Date(endMs).toISOString(), count },
    snapshots,
  }
}

/** A non-timestamp (rank) MapSnapshotsResponse of `count` snapshots. */
function rankResponse(count: number): MapSnapshotsResponse {
  return {
    datetime: false,
    horizon: { start: "0", end: String(count), count },
    snapshots: Array.from({ length: count }, (_, i) => String(i)),
  }
}

function axis(startIso: string, count: number, stepHours: number): Axis {
  return axisOf(snapshotsResponse(startIso, count, stepHours))!
}

function rankAxis(count: number): Axis {
  return axisOf(rankResponse(count))!
}

describe("axisOf", () => {
  it("is null when the horizon is null", () => {
    expect(axisOf({ datetime: true, horizon: null, snapshots: [] })).toBeNull()
  })

  it("parses a timestamp axis via epoch ms", () => {
    const a = axis("2013-03-05T00:00:00Z", 3, 1)
    expect(a.start).toBe(Date.parse("2013-03-05T00:00:00Z"))
    expect(a.end).toBe(Date.parse("2013-03-05T03:00:00Z"))
    expect(a.snapshots).toEqual([
      Date.parse("2013-03-05T00:00:00Z"),
      Date.parse("2013-03-05T01:00:00Z"),
      Date.parse("2013-03-05T02:00:00Z"),
    ])
  })

  it("parses a non-timestamp axis via Number", () => {
    const a = rankAxis(3)
    expect(a).toEqual({ datetime: false, snapshots: [0, 1, 2], start: 0, end: 3 })
  })
})

describe("offeredSteps", () => {
  it("gives all five for an hourly axis", () => {
    expect(offeredSteps(axis("2013-03-05T00:00:00Z", 5, 1))).toEqual(["all", "M", "W", "D", "snapshot"])
  })

  it("gives all five for a 3-hourly axis", () => {
    expect(offeredSteps(axis("2013-03-05T00:00:00Z", 5, 3))).toEqual(["all", "M", "W", "D", "snapshot"])
  })

  it("keeps only M for a 4-weekly (672h) axis", () => {
    expect(offeredSteps(axis("2013-03-05T00:00:00Z", 5, 672))).toEqual(["all", "M", "snapshot"])
  })

  it("gives only all/snapshot off a non-timestamp axis", () => {
    expect(offeredSteps(rankAxis(5))).toEqual(["all", "snapshot"])
  })

  it("gives all five for a single snapshot (median spacing defaults to 1h)", () => {
    expect(offeredSteps(axis("2013-03-05T00:00:00Z", 1, 1))).toEqual(["all", "M", "W", "D", "snapshot"])
  })
})

describe("medianSpacingHours", () => {
  it("is 1 with fewer than two snapshots", () => {
    expect(medianSpacingHours(axis("2013-03-05T00:00:00Z", 1, 1))).toBe(1)
    expect(medianSpacingHours(axis("2013-03-05T00:00:00Z", 0, 1))).toBe(1)
  })

  it("is the gap between snapshots", () => {
    expect(medianSpacingHours(axis("2013-03-05T00:00:00Z", 5, 3))).toBe(3)
  })
})

describe("bucketStarts", () => {
  // Tuesday 5 Mar 2013 00:00, 10 hourly days, crosses one week boundary (Monday 4 -> Monday 11)
  // and stays inside March, so exactly one month bucket.
  const a = axis("2013-03-05T00:00:00Z", 240, 1)

  it("gives 10 D starts", () => {
    const starts = bucketStarts(a, "D")
    expect(starts).toHaveLength(10)
    expect(starts[0]).toBe(Date.UTC(2013, 2, 5))
    expect(starts[9]).toBe(Date.UTC(2013, 2, 14))
  })

  it("gives 2 W starts, the first on the Monday before the axis start", () => {
    const starts = bucketStarts(a, "W")
    expect(starts).toEqual([Date.UTC(2013, 2, 4), Date.UTC(2013, 2, 11)])
  })

  it("gives 1 M start", () => {
    expect(bucketStarts(a, "M")).toEqual([Date.UTC(2013, 2, 1)])
  })

  it("returns the raw snapshots for snapshot", () => {
    expect(bucketStarts(a, "snapshot")).toEqual(a.snapshots)
  })

  it("returns [axis.start] for all", () => {
    expect(bucketStarts(a, "all")).toEqual([a.start])
  })

  it("truncates a Sunday snapshot to the Monday before it (getUTCDay() === 0 branch)", () => {
    // Sunday 10 Mar 2013 15:00.
    const sunday = axis("2013-03-10T15:00:00Z", 1, 1)
    expect(bucketStarts(sunday, "W")).toEqual([Date.UTC(2013, 2, 4)])
  })
})

describe("bucketLabel", () => {
  it("labels a month bucket", () => {
    expect(bucketLabel("M", Date.UTC(2013, 2, 1), true)).toBe("Mar 2013")
  })

  it("labels a week bucket with 'Week of'", () => {
    expect(bucketLabel("W", Date.UTC(2013, 2, 4), true)).toBe("Week of 4 Mar 2013")
  })

  it("labels a day bucket", () => {
    expect(bucketLabel("D", Date.UTC(2013, 2, 4), true)).toBe("4 Mar 2013")
  })

  it("labels a snapshot bucket with 24h time", () => {
    expect(bucketLabel("snapshot", Date.UTC(2013, 2, 4, 15, 0), true)).toBe("4 Mar 2013 15:00")
  })

  it("labels a non-timestamp bucket by rank", () => {
    expect(bucketLabel("snapshot", 12, false)).toBe("#12")
  })

  it("labels all as the whole horizon", () => {
    expect(bucketLabel("all", 0, true)).toBe("Whole horizon")
  })
})

describe("parseSelection / formatSelection round trip", () => {
  const a = axis("2013-03-05T00:00:00Z", 240, 1)

  it("reads an empty field as ALL", () => {
    expect(parseSelection("", a)).toEqual(ALL)
  })

  it("round trips every offered step", () => {
    for (const step of offeredSteps(a)) {
      const sel = { step, index: 0 }
      const field = formatSelection(sel, a)
      expect(parseSelection(field, a)).toEqual(sel)
    }
  })

  it("round trips a non-zero index", () => {
    const sel = { step: "D" as const, index: 3 }
    const field = formatSelection(sel, a)
    expect(field).toBe(`D/${new Date(bucketStarts(a, "D")[3]!).toISOString()}`)
    expect(parseSelection(field, a)).toEqual(sel)
  })

  it("round trips on a non-timestamp axis", () => {
    const r = rankAxis(5)
    const sel = { step: "snapshot" as const, index: 2 }
    const field = formatSelection(sel, r)
    expect(field).toBe("snapshot/2")
    expect(parseSelection(field, r)).toEqual(sel)
  })

  it("formats all as an empty string", () => {
    expect(formatSelection(ALL, a)).toBe("")
  })

  it("reads garbage as ALL", () => {
    expect(parseSelection("not-a-field", a)).toEqual(ALL)
  })

  it("reads an unoffered step as ALL", () => {
    const fourWeekly = axis("2013-03-05T00:00:00Z", 5, 672)
    const monthStart = bucketStarts(fourWeekly, "M")[0]!
    expect(parseSelection(`D/${new Date(monthStart).toISOString()}`, fourWeekly)).toEqual(ALL)
  })

  it("reads a start off the bucket grid as ALL", () => {
    expect(parseSelection("D/2013-03-05T12:00:00.000Z", a)).toEqual(ALL)
  })

  it("reads a start from another network as ALL", () => {
    expect(parseSelection("D/2020-01-01T00:00:00.000Z", a)).toEqual(ALL)
  })

  it("reads a blank rank as ALL, not bucket 0 (Number('') coerces to 0)", () => {
    const r = rankAxis(5)
    expect(parseSelection("snapshot/", r)).toEqual(ALL)
  })
})

describe("requestFor", () => {
  const a = axis("2013-03-05T00:00:00Z", 60, 1)

  it("is null for all", () => {
    expect(requestFor({ step: "all", index: 0 }, a)).toEqual({ step: "all", window: null })
  })

  it("is null for M", () => {
    expect(requestFor({ step: "M", index: 0 }, a)).toEqual({ step: "M", window: null })
  })

  it("is null for W", () => {
    expect(requestFor({ step: "W", index: 0 }, a)).toEqual({ step: "W", window: null })
  })

  it("gives the [0, 48) block for indices 0..47 at snapshot", () => {
    const starts = bucketStarts(a, "snapshot")
    const expected = { step: "snapshot", window: { start: new Date(starts[0]!).toISOString(), end: new Date(starts[48]!).toISOString() } }
    expect(requestFor({ step: "snapshot", index: 0 }, a)).toEqual(expected)
    expect(requestFor({ step: "snapshot", index: 47 }, a)).toEqual(expected)
  })

  it("gives the [48, n) block, ending at axis.end, for index 48 at snapshot", () => {
    const starts = bucketStarts(a, "snapshot")
    const result = requestFor({ step: "snapshot", index: 48 }, a)
    expect(result).toEqual({
      step: "snapshot",
      window: { start: new Date(starts[48]!).toISOString(), end: new Date(a.end).toISOString() },
    })
  })

  it("ends the sole block at axis.end when a step has fewer than one window's worth of buckets", () => {
    const small = axis("2013-03-05T00:00:00Z", 10, 24) // 10 D starts, well under 48
    const starts = bucketStarts(small, "D")
    const result = requestFor({ step: "D", index: 5 }, small)
    expect(result).toEqual({
      step: "D",
      window: { start: new Date(starts[0]!).toISOString(), end: new Date(small.end).toISOString() },
    })
  })

  it("is null on a non-timestamp axis regardless of step", () => {
    expect(requestFor({ step: "snapshot", index: 0 }, rankAxis(60))).toEqual({ step: "snapshot", window: null })
  })
})

describe("frameIndex", () => {
  const steps: MapFrameSteps = {
    start: ["2013-03-04T00:00:00", "2013-03-05T00:00:00", "2013-03-06T00:00:00"],
    weight: [24, 24, 24],
  }

  it("finds the matching index", () => {
    expect(frameIndex(steps, Date.parse("2013-03-05T00:00:00Z"), true)).toBe(1)
  })

  it("returns null when nothing matches", () => {
    expect(frameIndex(steps, Date.parse("2020-01-01T00:00:00Z"), true)).toBeNull()
  })

  it("matches ranks on a non-timestamp axis", () => {
    const rankSteps: MapFrameSteps = { start: ["0", "1", "2"], weight: [1, 1, 1] }
    expect(frameIndex(rankSteps, 2, false)).toBe(2)
    expect(frameIndex(rankSteps, 5, false)).toBeNull()
  })
})

describe("frameTables", () => {
  const frames: MapFramesResponse = {
    carrier: "AC",
    has_results: true,
    datetime: true,
    step: "D",
    units: { energy_balance: "MWh", flow: "MW" },
    horizon: { start: "2013-03-04T00:00:00", end: "2013-03-07T00:00:00", count: 3 },
    transmission_carriers: [],
    steps: { start: ["s0", "s1", "s2"], weight: [24, 24, 24] },
    buses: {
      bus: ["b1", "b2"],
      carrier: ["AC", "AC"],
      energy: [
        [1, 2],
        [3, 4],
        [5, 6],
      ],
    },
    branches: {
      name: ["l1"],
      component: ["Line"],
      carrier: ["AC"],
      flow: [[10], [20], [30]],
    },
  }

  it("picks column k untouched, with no arithmetic", () => {
    const { buses, branches } = frameTables(frames, 1)
    expect(buses).toEqual({ bus: ["b1", "b2"], carrier: ["AC", "AC"], value: [3, 4] })
    expect(branches).toEqual({ component: ["Line"], name: ["l1"], value: [20] })
  })
})

describe("frameValues", () => {
  it("returns row 0 for a non-time-varying (steps: null) payload, ignoring k", () => {
    const values: SourceValuesResponse = {
      aggregation: null,
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: null,
      name: ["b1", "b2", "b3"],
      source: "installed_capacity",
      step: "all",
      steps: null,
      time_varying: false,
      unit: "MW",
      values: [[10, null, 30]],
    }
    expect(frameValues(values, 5)).toEqual([10, null, 30])
  })

  it("returns column k for a time-varying payload", () => {
    const values: SourceValuesResponse = {
      aggregation: "sum",
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: null,
      name: ["b1", "b2"],
      source: "energy_balance",
      step: "D",
      steps: { start: ["s0", "s1", "s2"], weight: [24, 24, 24] },
      time_varying: true,
      unit: "MWh",
      values: [
        [1, 2],
        [3, 4],
        [5, 6],
      ],
    }
    expect(frameValues(values, 1)).toEqual([3, 4])
  })

  it("treats a string cell as null defensively", () => {
    const values: SourceValuesResponse = {
      aggregation: null,
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: null,
      name: ["b1"],
      source: "installed_capacity",
      step: "all",
      steps: null,
      time_varying: false,
      unit: "MW",
      values: [["not-a-number"]],
    }
    expect(frameValues(values, 0)).toEqual([null])
  })
})

describe("tickLayout", () => {
  const a: Axis = { datetime: false, snapshots: [], start: 0, end: 1000 }

  it("gives ticks when width/n is not below BAND_PX", () => {
    const times = Array.from({ length: 200 }, (_, i) => i * 5)
    expect(tickLayout(times, a, 600).kind).toBe("ticks")
  })

  it("gives a band at the exact threshold width/n < 3", () => {
    const times = Array.from({ length: 300 }, (_, i) => i * 3)
    expect(tickLayout(times, a, 600)).toEqual({ kind: "band" })
  })

  it("clamps x for a time before the horizon start", () => {
    const result = tickLayout([-500, 500], a, 600)
    expect(result).toEqual({ kind: "ticks", x: [0, 0.5] })
  })
})

describe("densityText", () => {
  it("reports hours under a day", () => {
    expect(densityText(axis("2013-03-05T00:00:00Z", 5, 1))).toBe("5 snapshots · every 1 h")
    expect(densityText(axis("2013-03-05T00:00:00Z", 5, 3))).toBe("5 snapshots · every 3 h")
  })

  it("reports whole days under a week", () => {
    expect(densityText(axis("2013-03-05T00:00:00Z", 5, 24))).toBe("5 snapshots · every 1 d")
  })

  it("reports whole weeks", () => {
    expect(densityText(axis("2013-03-05T00:00:00Z", 5, 672))).toBe("5 snapshots · every 4 wk")
  })

  it("drops the spacing on a non-timestamp axis", () => {
    expect(densityText(rankAxis(5))).toBe("5 snapshots")
  })
})
