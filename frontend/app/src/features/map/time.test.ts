import { describe, expect, it } from "vitest"
import type { MapFramesResponse, MapHorizon, SourceValuesResponse } from "@/lib/api/client"
import {
  advance,
  aggregateFrames,
  aggregateValues,
  describeStep,
  formatRange,
  horizonSpan,
  labelAt,
  parseRange,
  pickStep,
  snapRange,
  STEP_HOURS,
  stepIndices,
  windowFor,
} from "./time"

/** A 10-day hourly horizon, 240 positions (hours), starting at midnight UTC. */
const datetimeHorizon: MapHorizon = {
  start: "2024-01-01T00:00:00.000Z",
  end: "2024-01-11T00:00:00.000Z",
  count: 240,
}

/** A 50-snapshot non-timestamp horizon. */
const snapshotHorizon: MapHorizon = { start: "0", end: "50", count: 50 }

describe("pickStep", () => {
  it("is snapshot when the axis is not a timestamp, regardless of span", () => {
    expect(pickStep(10, false)).toBe("snapshot")
    expect(pickStep(10000, false)).toBe("snapshot")
  })

  it("is h at and below the 72h threshold", () => {
    expect(pickStep(72, true)).toBe("h")
    expect(pickStep(1, true)).toBe("h")
  })

  it("is D above 72h and at or below the 90d threshold", () => {
    expect(pickStep(73, true)).toBe("D")
    expect(pickStep(24 * 90, true)).toBe("D")
  })

  it("is W above the 90d threshold", () => {
    expect(pickStep(24 * 90 + 1, true)).toBe("W")
  })
})

describe("horizonSpan", () => {
  it("is hours since start for a timestamp axis", () => {
    expect(horizonSpan(datetimeHorizon, true)).toBe(240)
  })

  it("is the snapshot count otherwise", () => {
    expect(horizonSpan(snapshotHorizon, false)).toBe(50)
  })
})

describe("parseRange / formatRange round trip", () => {
  it("formats the whole horizon as an empty string", () => {
    expect(formatRange({ start: 0, end: 240 }, datetimeHorizon, true)).toBe("")
    expect(formatRange({ start: 0, end: 50 }, snapshotHorizon, false)).toBe("")
  })

  it("parses an empty field as the whole horizon", () => {
    expect(parseRange("", datetimeHorizon, true, "h")).toEqual({ start: 0, end: 240 })
    expect(parseRange("", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
  })

  it("parses garbage as the whole horizon", () => {
    expect(parseRange("not-a-range", datetimeHorizon, true, "h")).toEqual({ start: 0, end: 240 })
    expect(parseRange("only-one-part", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
    expect(parseRange("abc/def", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
  })

  it("rejects a field with an empty side instead of treating it as a real range", () => {
    // on a non-timestamp axis Number("") is 0, so a naive split would read these as {10,0} and {0,1}
    expect(parseRange("10/", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
    expect(parseRange("/10", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
    expect(parseRange("/", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
    expect(parseRange(" /10", snapshotHorizon, false, "snapshot")).toEqual({ start: 0, end: 50 })
  })

  it("round trips on ISO timestamps", () => {
    const r = { start: 24, end: 96 }
    const field = formatRange(r, datetimeHorizon, true)
    expect(field).toBe("2024-01-02T00:00:00.000Z/2024-01-05T00:00:00.000Z")
    expect(parseRange(field, datetimeHorizon, true, "h")).toEqual(r)
  })

  it("round trips on positions", () => {
    const r = { start: 10, end: 30 }
    const field = formatRange(r, snapshotHorizon, false)
    expect(field).toBe("10/30")
    expect(parseRange(field, snapshotHorizon, false, "snapshot")).toEqual(r)
  })

  it("clamps a parsed range into [0, span]", () => {
    const field = "2023-12-01T00:00:00.000Z/2024-02-01T00:00:00.000Z"
    expect(parseRange(field, datetimeHorizon, true, "h")).toEqual({ start: 0, end: 240 })
  })

  it("widens a range narrower than one step", () => {
    // one-hour range at step D (24h) should widen to a full 24h step
    expect(parseRange("2024-01-02T00:00:00.000Z/2024-01-02T01:00:00.000Z", datetimeHorizon, true, "D")).toEqual({
      start: 24,
      end: 48,
    })
  })

  it("widens a range that would overflow to end exactly at the horizon", () => {
    // last hour of the horizon, widened at step D, cannot extend past the horizon end
    expect(parseRange("2024-01-10T23:00:00.000Z/2024-01-11T00:00:00.000Z", datetimeHorizon, true, "D")).toEqual({
      start: 216,
      end: 240,
    })
  })
})

describe("offset-less timestamps (naive UTC)", () => {
  // the server's snapshot axis is a naive TIMESTAMP - map_frames emits offset-less ISO
  // strings like "2024-01-01T00:00:00" with no Z, which must parse as UTC, never local time
  const naiveHorizon: MapHorizon = {
    start: "2024-01-01T00:00:00",
    end: "2024-07-01T00:00:00",
    count: 4368,
  }

  it("spans the offset-less horizon in whole UTC hours", () => {
    expect(horizonSpan(naiveHorizon, true)).toBe(4368)
  })

  it("round trips a range through parseRange/formatRange on an offset-less horizon", () => {
    const r = { start: 24, end: 48 }
    const field = formatRange(r, naiveHorizon, true)
    expect(parseRange(field, naiveHorizon, true, "h")).toEqual(r)
  })

  it("selects step indices from offset-less step labels", () => {
    const steps = {
      start: ["2024-01-01T00:00:00", "2024-01-02T00:00:00", "2024-01-03T00:00:00"],
      weight: [24, 24, 24],
    }
    expect(stepIndices(steps, { start: 24, end: 72 }, naiveHorizon, true)).toEqual([1, 2])
  })

  it("labels an offset-less position in UTC, not the local timezone", () => {
    expect(labelAt(24, naiveHorizon, true)).toBe("2 Jan 2024, 00:00")
  })
})

describe("snapRange", () => {
  it("floors start and ceils end to step multiples", () => {
    expect(snapRange({ start: 5, end: 20 }, "D", 240)).toEqual({ start: 0, end: 24 })
    expect(snapRange({ start: 25, end: 47 }, "D", 240)).toEqual({ start: 24, end: 48 })
  })

  it("clamps into [0, span]", () => {
    expect(snapRange({ start: -10, end: 250 }, "D", 240)).toEqual({ start: 0, end: 240 })
  })
})

describe("windowFor", () => {
  it("is null for every step but h", () => {
    expect(windowFor({ start: 0, end: 100 }, "D", datetimeHorizon)).toBeNull()
    expect(windowFor({ start: 0, end: 100 }, "W", datetimeHorizon)).toBeNull()
    expect(windowFor({ start: 0, end: 50 }, "snapshot", datetimeHorizon)).toBeNull()
  })

  it("snaps to whole days and pads 72h each side for h", () => {
    // range within day 2 (hours 24-48), snapped to [24, 48), padded to [-48, 120) -> clamped to [0, 120)
    const w = windowFor({ start: 30, end: 40 }, "h", datetimeHorizon)
    expect(w).toEqual({ start: "2024-01-01T00:00:00.000Z", end: "2024-01-06T00:00:00.000Z" })
  })

  it("clamps the padded window to the horizon", () => {
    // snapped [0, 24), padded to [-72, 96) -> clamped to [0, 96)
    const w = windowFor({ start: 0, end: 24 }, "h", datetimeHorizon)
    expect(w).toEqual({ start: "2024-01-01T00:00:00.000Z", end: "2024-01-05T00:00:00.000Z" })
  })
})

describe("stepIndices", () => {
  const steps = {
    start: ["2024-01-01T00:00:00.000Z", "2024-01-02T00:00:00.000Z", "2024-01-03T00:00:00.000Z", "2024-01-04T00:00:00.000Z"],
    weight: [24, 24, 24, 24],
  }

  it("selects exactly the steps starting inside the range", () => {
    expect(stepIndices(steps, { start: 24, end: 72 }, datetimeHorizon, true)).toEqual([1, 2])
  })

  it("excludes a step starting exactly at the range end", () => {
    expect(stepIndices(steps, { start: 0, end: 24 }, datetimeHorizon, true)).toEqual([0])
  })

  it("returns an empty list when nothing matches", () => {
    expect(stepIndices(steps, { start: 1000, end: 2000 }, datetimeHorizon, true)).toEqual([])
  })

  it("includes a leading calendar-anchored bucket whose start lies before the horizon", () => {
    // Jan 1 2013 is a Tuesday, so a weekly date_trunc bucket truncates to the
    // prior Monday, Dec 31 2012 - a negative position on a horizon starting
    // Jan 1. The whole-horizon range must still pick it up.
    const weeklyHorizon: MapHorizon = { start: "2013-01-01T00:00:00.000Z", end: "2013-01-15T00:00:00.000Z", count: 336 }
    const weeklySteps = {
      start: ["2012-12-31T00:00:00.000Z", "2013-01-07T00:00:00.000Z", "2013-01-14T00:00:00.000Z"],
      weight: [168, 168, 168],
    }
    expect(stepIndices(weeklySteps, { start: 0, end: 336 }, weeklyHorizon, true)).toEqual([0, 1, 2])
  })
})

describe("aggregateFrames", () => {
  const frames: MapFramesResponse = {
    carrier: "AC",
    has_results: true,
    datetime: true,
    step: "h",
    units: { energy_balance: "MWh", flow: "MW" },
    horizon: datetimeHorizon,
    transmission_carriers: [],
    steps: { start: ["s0", "s1", "s2"], weight: [1, 2, 3] },
    buses: {
      bus: ["b1", "b2"],
      carrier: ["AC", "AC"],
      energy: [
        [1, null],
        [2, 10],
        [3, 20],
      ],
    },
    branches: {
      name: ["l1"],
      component: ["Line"],
      carrier: ["AC"],
      flow: [[10], [null], [30]],
    },
  }

  it("sums energy per row over the given indices", () => {
    const { buses } = aggregateFrames(frames, [0, 1, 2])
    expect(buses.value).toEqual([6, 30])
    expect(buses.bus).toEqual(["b1", "b2"])
    expect(buses.carrier).toEqual(["AC", "AC"])
  })

  it("keeps a row null when every selected frame is null for it", () => {
    const { buses } = aggregateFrames(frames, [0])
    expect(buses.value).toEqual([1, null])
  })

  it("weights the flow mean by the step weight, skipping null frames", () => {
    const { branches } = aggregateFrames(frames, [0, 1, 2])
    // (10*1 + 30*3) / (1+3) = 100/4 = 25, index 1 is null and excluded
    expect(branches.value).toEqual([25])
    expect(branches.component).toEqual(["Line"])
    expect(branches.name).toEqual(["l1"])
  })

  it("gives all-null values for an empty index list, keeping the row labels", () => {
    const { buses, branches } = aggregateFrames(frames, [])
    expect(buses.value).toEqual([null, null])
    expect(buses.bus).toEqual(["b1", "b2"])
    expect(branches.value).toEqual([null])
    expect(branches.name).toEqual(["l1"])
  })

  it("gives a null flow, not a fabricated zero, when the selected weights sum to zero", () => {
    const zeroWeightFrames: MapFramesResponse = {
      ...frames,
      steps: { start: ["s0"], weight: [0] },
      branches: { ...frames.branches, flow: [[10]] },
    }
    const { branches } = aggregateFrames(zeroWeightFrames, [0])
    expect(branches.value).toEqual([null])
  })
})

describe("aggregateValues", () => {
  it("passes a static (non-time-varying) payload's single row through, coerced to numbers", () => {
    const values: SourceValuesResponse = {
      aggregation: null,
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: datetimeHorizon,
      name: ["b1", "b2", "b3"],
      source: "installed_capacity",
      step: "h",
      steps: null,
      time_varying: false,
      unit: "MW",
      values: [[10, null, 30]],
    }
    expect(aggregateValues(values, [0])).toEqual([10, null, 30])
  })

  it("treats a string cell as null defensively, since pickers are numeric-only", () => {
    const values: SourceValuesResponse = {
      aggregation: null,
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: datetimeHorizon,
      name: ["b1"],
      source: "installed_capacity",
      step: "h",
      steps: null,
      time_varying: false,
      unit: "MW",
      values: [["not-a-number"]],
    }
    expect(aggregateValues(values, [0])).toEqual([null])
  })

  it("sums an energy row over the selected steps, matching aggregateFrames' hand-computed sum", () => {
    // same fixture as aggregateFrames' "sums energy per row" case: b1 = 1+2+3 = 6, b2 = null+10+20 = 30
    const values: SourceValuesResponse = {
      aggregation: "sum",
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: datetimeHorizon,
      name: ["b1", "b2"],
      source: "energy_balance",
      step: "h",
      steps: { start: ["s0", "s1", "s2"], weight: [1, 2, 3] },
      time_varying: true,
      unit: "MWh",
      values: [
        [1, null],
        [2, 10],
        [3, 20],
      ],
    }
    expect(aggregateValues(values, [0, 1, 2])).toEqual([6, 30])
  })

  it("weight-averages a mean row over the selected steps, matching aggregateFrames' hand-computed mean", () => {
    // same fixture as aggregateFrames' "weights the flow mean" case: (10*1 + 30*3) / (1+3) = 25
    const values: SourceValuesResponse = {
      aggregation: "mean",
      component: "Line",
      datetime: true,
      dtype: "numeric",
      horizon: datetimeHorizon,
      name: ["l1"],
      source: "flow",
      step: "h",
      steps: { start: ["s0", "s1", "s2"], weight: [1, 2, 3] },
      time_varying: true,
      unit: "MW",
      values: [[10], [null], [30]],
    }
    expect(aggregateValues(values, [0, 1, 2])).toEqual([25])
  })

  it("is null for a member whose every selected step is null", () => {
    const values: SourceValuesResponse = {
      aggregation: "sum",
      component: "Bus",
      datetime: true,
      dtype: "numeric",
      horizon: datetimeHorizon,
      name: ["b1"],
      source: "energy_balance",
      step: "h",
      steps: { start: ["s0", "s1"], weight: [1, 1] },
      time_varying: true,
      unit: "MWh",
      values: [[null], [null]],
    }
    expect(aggregateValues(values, [0, 1])).toEqual([null])
  })
})

describe("advance", () => {
  it("shifts both ends by one step, keeping the width", () => {
    expect(advance({ start: 0, end: 24 }, "D", 240)).toEqual({ start: 24, end: 48 })
  })

  it("wraps to start = 0 when end would pass the span, keeping the width", () => {
    expect(advance({ start: 216, end: 240 }, "D", 240)).toEqual({ start: 0, end: 24 })
  })

  it("does not wrap when the shifted end lands exactly on the span", () => {
    expect(advance({ start: 192, end: 216 }, "D", 240)).toEqual({ start: 216, end: 240 })
  })
})

describe("describeStep", () => {
  it("has the exact wording for every step", () => {
    expect(describeStep("h")).toBe("1 frame = 1 hour")
    expect(describeStep("D")).toBe("1 day")
    expect(describeStep("W")).toBe("1 week")
    expect(describeStep("snapshot")).toBe("1 snapshot")
  })
})

describe("labelAt", () => {
  it("formats a timestamp axis position as a human date", () => {
    expect(labelAt(0, datetimeHorizon, true)).toBe("1 Jan 2024, 00:00")
  })

  it("formats a non-timestamp axis position as a snapshot index", () => {
    expect(labelAt(12, snapshotHorizon, false)).toBe("#12")
  })
})

describe("STEP_HOURS", () => {
  it("matches the shared step-to-hours mapping", () => {
    expect(STEP_HOURS).toEqual({ snapshot: 1, h: 1, D: 24, W: 168 })
  })
})
