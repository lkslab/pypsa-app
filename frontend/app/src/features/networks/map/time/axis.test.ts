import { describe, expect, it } from "vitest"
import type { MapSteps, MapSnapshotsResponse, SourceValuesResponse, Step } from "@/lib/api/types"
import {
  ALL,
  axisOf,
  bucketLabel,
  bucketStarts,
  densityText,
  formatSelection,
  frameIndex,
  frameValues,
  parseSelection,
  requestFor,
  tickLayout,
  type Axis,
} from "./axis"

const HOUR = 60 * 60 * 1000
const DAY = 24 * HOUR

/** `count` ISO strings `stepMs` apart from `startMs`, offset-less like the server's naive timestamps. */
function isoRange(startMs: number, count: number, stepMs: number): string[] {
  return Array.from({ length: count }, (_, i) =>
    new Date(startMs + i * stepMs).toISOString().slice(0, 19),
  )
}

/**
 * A datetime MapSnapshotsResponse of `count` snapshots, `stepHours` apart,
 * starting at `startIso`, with the bucket starts and offered steps the
 * server would send.
 */
function snapshotsResponse(
  startIso: string,
  count: number,
  stepHours: number,
  steps: MapSnapshotsResponse["steps"] = {},
  offered: Step[] = ["all", "snapshot"],
): MapSnapshotsResponse {
  const startMs = Date.parse(startIso)
  const endMs = startMs + count * stepHours * HOUR
  return {
    datetime: true,
    horizon: { start: startIso, end: new Date(endMs).toISOString(), count },
    snapshots: isoRange(startMs, count, stepHours * HOUR),
    steps,
    offered,
  }
}

/** A non-timestamp (rank) MapSnapshotsResponse of `count` snapshots. */
function rankResponse(count: number): MapSnapshotsResponse {
  return {
    datetime: false,
    horizon: { start: "0", end: String(count), count },
    snapshots: Array.from({ length: count }, (_, i) => String(i)),
    steps: {},
    offered: ["all", "snapshot"],
  }
}

/** Tuesday 5 Mar 2013 00:00, 10 hourly days, giving 10 D, 2 W and 1 M buckets. */
const TEN_DAYS = snapshotsResponse(
  "2013-03-05T00:00:00Z",
  240,
  1,
  {
    M: ["2013-03-01T00:00:00"],
    W: ["2013-03-04T00:00:00", "2013-03-11T00:00:00"],
    D: isoRange(Date.UTC(2013, 2, 5), 10, DAY),
  },
  ["all", "M", "W", "D", "snapshot"],
)

function rankAxis(count: number): Axis {
  return axisOf(rankResponse(count))!
}

describe("axisOf", () => {
  it("is null when the horizon is null", () => {
    expect(
      axisOf({ datetime: true, horizon: null, snapshots: [], steps: {}, offered: [] }),
    ).toBeNull()
  })

  it("parses a timestamp axis via epoch ms, offset-less values as UTC", () => {
    const a = axisOf(snapshotsResponse("2013-03-05T00:00:00Z", 3, 1))!
    expect(a.datetime).toBe(true)
    expect(a.start).toBe(Date.parse("2013-03-05T00:00:00Z"))
    expect(a.end).toBe(Date.parse("2013-03-05T03:00:00Z"))
    expect(a.snapshots).toEqual([
      Date.parse("2013-03-05T00:00:00Z"),
      Date.parse("2013-03-05T01:00:00Z"),
      Date.parse("2013-03-05T02:00:00Z"),
    ])
  })

  it("maps each calendar step's starts to buckets and keeps the offered order", () => {
    const a = axisOf(TEN_DAYS)!
    expect(a.buckets.M).toEqual([Date.UTC(2013, 2, 1)])
    expect(a.buckets.W).toEqual([Date.UTC(2013, 2, 4), Date.UTC(2013, 2, 11)])
    expect(a.buckets.D).toHaveLength(10)
    expect(a.buckets.D[9]).toBe(Date.UTC(2013, 2, 14))
    expect(a.offered).toEqual(["all", "M", "W", "D", "snapshot"])
  })

  it("parses a non-timestamp axis via Number, with no calendar buckets", () => {
    expect(rankAxis(3)).toEqual({
      datetime: false,
      snapshots: [0, 1, 2],
      start: 0,
      end: 3,
      buckets: { M: [], W: [], D: [] },
      offered: ["all", "snapshot"],
    })
  })
})

describe("bucketStarts", () => {
  const a = axisOf(TEN_DAYS)!

  it("gives the response's starts for a calendar step", () => {
    expect(bucketStarts(a, "D")).toBe(a.buckets.D)
    expect(bucketStarts(a, "W")).toBe(a.buckets.W)
    expect(bucketStarts(a, "M")).toBe(a.buckets.M)
  })

  it("returns the raw snapshots for snapshot", () => {
    expect(bucketStarts(a, "snapshot")).toEqual(a.snapshots)
  })

  it("returns [axis.start] for all", () => {
    expect(bucketStarts(a, "all")).toEqual([a.start])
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
  const a = axisOf(TEN_DAYS)!

  it("reads an empty field as ALL", () => {
    expect(parseSelection("", a)).toEqual(ALL)
  })

  it("round trips every offered step", () => {
    for (const step of a.offered) {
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

  it("reads a step the response does not offer as ALL", () => {
    const monthly = axisOf(
      snapshotsResponse("2013-03-05T00:00:00Z", 5, 672, { M: ["2013-03-01T00:00:00"] }, [
        "all",
        "M",
        "snapshot",
      ]),
    )!
    expect(parseSelection("D/2013-03-01T00:00:00.000Z", monthly)).toEqual(ALL)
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
  const a = axisOf(snapshotsResponse("2013-03-05T00:00:00Z", 60, 1))!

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
    const expected = {
      step: "snapshot",
      window: {
        start: new Date(starts[0]!).toISOString(),
        end: new Date(starts[48]!).toISOString(),
      },
    }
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
    const small = axisOf(TEN_DAYS)!
    const starts = bucketStarts(small, "D")
    const result = requestFor({ step: "D", index: 5 }, small)
    expect(result).toEqual({
      step: "D",
      window: { start: new Date(starts[0]!).toISOString(), end: new Date(small.end).toISOString() },
    })
  })

  it("is null on a non-timestamp axis regardless of step", () => {
    expect(requestFor({ step: "snapshot", index: 0 }, rankAxis(60))).toEqual({
      step: "snapshot",
      window: null,
    })
  })
})

describe("frameIndex", () => {
  const steps: MapSteps = {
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
    const rankSteps: MapSteps = { start: ["0", "1", "2"], weight: [1, 1, 1] }
    expect(frameIndex(rankSteps, 2, false)).toBe(2)
    expect(frameIndex(rankSteps, 5, false)).toBeNull()
  })
})

describe("frameValues", () => {
  it("returns row 0 for a non-time-varying (steps: null) payload, ignoring k", () => {
    const values: SourceValuesResponse = {
      unit: "MW",
      signed: false,
      time_varying: false,
      members: ["b1", "b2", "b3"],
      component: null,
      carrier: null,
      steps: null,
      values: [[10, null, 30]],
    }
    expect(frameValues(values, 5)).toEqual([10, null, 30])
  })

  it("returns column k for a time-varying payload", () => {
    const values: SourceValuesResponse = {
      unit: "MWh",
      signed: false,
      time_varying: true,
      members: ["b1", "b2"],
      component: null,
      carrier: null,
      steps: { start: ["s0", "s1", "s2"], weight: [24, 24, 24] },
      values: [
        [1, 2],
        [3, 4],
        [5, 6],
      ],
    }
    expect(frameValues(values, 1)).toEqual([3, 4])
  })
})

describe("tickLayout", () => {
  const a: Axis = {
    datetime: false,
    snapshots: [],
    start: 0,
    end: 1000,
    buckets: { M: [], W: [], D: [] },
    offered: [],
  }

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
  it("is the snapshot count", () => {
    expect(densityText(axisOf(snapshotsResponse("2013-03-05T00:00:00Z", 48, 1))!)).toBe(
      "48 snapshots",
    )
  })

  it("is the snapshot count on a non-timestamp axis too", () => {
    expect(densityText(rankAxis(5))).toBe("5 snapshots")
  })
})
