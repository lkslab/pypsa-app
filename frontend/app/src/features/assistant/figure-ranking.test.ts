/**
 * The Figure ranking chart's option: one line per ledger row across
 * decisions, gaps where a plot was no candidate or the decision skipped, the
 * two stepped bars, markers by tier, and only the top lines shown at first.
 */
import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import {
  FIRE_BAR,
  REF_BAR,
  lineColors,
  SHOWN_LINES,
  decisionLabel,
  rankingLines,
  rankingOption,
  type FigureCandidate,
  type FigureDecision,
} from "./figure-ranking"

const candidate = (rowId: string, value: number, patch: Partial<FigureCandidate> = {}): FigureCandidate => ({
  row_id: rowId,
  alias: "f1",
  slug: rowId.split("#")[1] ?? rowId,
  label: `${rowId} label`,
  family: "results",
  rank: 1,
  value,
  relevance: value,
  p_none: 0.15,
  prior: 0.6,
  novelty: 1,
  stage_fit: 1,
  inputs_open: 0,
  entropy: 0,
  bar: 0.5,
  tier: null,
  entry_id: null,
  ...patch,
})

const decision = (index: number, candidates: FigureCandidate[], patch: Partial<FigureDecision> = {}): FigureDecision => ({
  id: `d${index}`,
  index,
  created_at: "2026-10-27T10:00:00Z",
  message_id: null,
  mode: "turn",
  provider: "jev",
  stage: "post-oracle",
  skipped: null,
  cost: 0.4,
  terms: { base: 0.35, early: 0.05 },
  fire_bar: 0.53,
  ref_bar: 0.65,
  k: 2,
  model_cost: 0.001,
  candidates,
  ...patch,
})

type Series = { name: string; id?: string; data: unknown[]; step?: string }
const series = (option: ReturnType<typeof rankingOption>) => option.series as Series[]

describe("rankingLines", () => {
  it("keys a line by ledger row, so changing aliases do not split it", () => {
    const lines = rankingLines([
      decision(1, [candidate("n#a", 0.2, { alias: "f1" }), candidate("n#b", 0.4, { alias: "f2" })]),
      decision(2, [candidate("n#a", 0.6, { alias: "f2" })]),
    ])

    expect(lines.map((l) => l.rowId)).toEqual(["n#a", "n#b"])
    expect(lines[0]!.points.map((p) => p?.value ?? null)).toEqual([0.2, 0.6])
    expect(lines[1]!.points.map((p) => p?.value ?? null)).toEqual([0.4, null])
  })

  it("keeps two rows with one label apart", () => {
    const lines = rankingLines([
      decision(1, [candidate("x#a", 0.5, { label: "Same" }), candidate("y#a", 0.4, { label: "Same" })]),
    ])

    expect(lines.map((l) => l.name)).toEqual(["Same", "Same #2"])
  })
})

describe("rankingOption", () => {
  const theme = chartTheme(false)

  it("draws both bars stepped, with gaps on a skipped decision", () => {
    const option = rankingOption(
      [
        decision(1, [candidate("n#a", 0.3)]),
        decision(2, [], { skipped: "no_provider", cost: null, fire_bar: null, ref_bar: null, terms: {} }),
        decision(3, [candidate("n#a", 0.7)]),
      ],
      theme,
    )

    const [fire, ref, line] = series(option)
    expect([fire!.name, ref!.name]).toEqual([FIRE_BAR, REF_BAR])
    expect(fire!.step).toBe("middle")
    expect(fire!.data).toEqual([0.53, null, 0.53])
    expect(ref!.data).toEqual([0.65, null, 0.65])
    expect(line!.data[1]).toBeNull()
    const xAxis = option.xAxis as { data: string[] }
    expect(xAxis.data[1]).toContain("no decision model")
  })

  it("marks a chat card filled and a board-only figure as a ring", () => {
    const option = rankingOption(
      [decision(1, [candidate("n#a", 0.9, { tier: "ref" }), candidate("n#b", 0.8, { tier: "board", rank: 2 })])],
      theme,
    )

    const [, , ref, board] = series(option)
    expect(ref!.data[0]).toMatchObject({ value: 0.9, symbol: "circle", symbolSize: 10 })
    expect(board!.data[0]).toMatchObject({ value: 0.8, symbol: "emptyCircle", symbolSize: 10 })
  })

  it("shows the top lines by peak value and leaves the rest in the legend", () => {
    const many = Array.from({ length: SHOWN_LINES + 2 }, (_, i) => candidate(`n#p${i}`, i / 20))
    const option = rankingOption([decision(1, many)], theme)

    const selected = (option.legend as { selected: Record<string, boolean> }).selected
    expect(Object.values(selected).filter(Boolean)).toHaveLength(SHOWN_LINES)
    expect(selected["n#p0 label"]).toBe(false)
    expect(selected[`n#p${SHOWN_LINES + 1} label`]).toBe(true)
  })

  it("shows a plot that led an early decision before a later one's runners-up", () => {
    const runnersUp = Array.from({ length: SHOWN_LINES }, (_, i) =>
      candidate(`n#late${i}`, 0.5 + i / 100, { rank: i + 2 }),
    )
    const option = rankingOption(
      [
        decision(1, [candidate("n#early", 0.1, { rank: 1 })]),
        decision(2, [candidate("n#top", 0.9, { rank: 1 }), ...runnersUp]),
      ],
      theme,
    )

    const selected = (option.legend as { selected: Record<string, boolean> }).selected
    expect(selected["n#early label"]).toBe(true)
    expect(selected["n#top label"]).toBe(true)
    expect(Object.values(selected).filter(Boolean)).toHaveLength(SHOWN_LINES)
  })

  it("gives each line its own colour, the one the plot list shows", () => {
    const decisions = [decision(1, [candidate("n#a", 0.9), candidate("n#b", 0.5, { rank: 2 })])]
    const option = rankingOption(decisions, theme)

    const colors = lineColors(rankingLines(decisions), theme)
    const [, , a, b] = option.series as { lineStyle: { color: string }; itemStyle: { color: string } }[]
    expect(a!.lineStyle.color).toBe(colors.get("n#a"))
    expect(b!.itemStyle.color).toBe(colors.get("n#b"))
    expect(colors.get("n#a")).not.toBe(colors.get("n#b"))
  })

  it("lets a toggle hide a shown line and show a hidden one", () => {
    const many = Array.from({ length: SHOWN_LINES + 1 }, (_, i) => candidate(`n#p${i}`, i / 20))
    const option = rankingOption([decision(1, many)], theme, { "n#p0 label": true, [`n#p${SHOWN_LINES} label`]: false })

    const selected = (option.legend as { selected: Record<string, boolean> }).selected
    expect(selected["n#p0 label"]).toBe(true)
    expect(selected[`n#p${SHOWN_LINES} label`]).toBe(false)
  })

  it("reaches below zero when an event's bar does", () => {
    const option = rankingOption(
      [decision(1, [candidate("n#a", 0.6)], { mode: "event", cost: -0.25, fire_bar: -0.1, ref_bar: 0 })],
      theme,
    )

    expect((option.yAxis as { min: number }).min).toBeLessThan(0)
  })
})

describe("decisionLabel", () => {
  it("marks events and seeds apart from turns", () => {
    expect(decisionLabel({ index: 3, mode: "turn" })).toBe("T3")
    expect(decisionLabel({ index: 4, mode: "event" })).toBe("◆4")
    expect(decisionLabel({ index: 5, mode: "seed" })).toBe("S5")
  })
})
