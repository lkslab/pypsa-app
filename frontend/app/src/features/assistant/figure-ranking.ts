/**
 * The Figure ranking tab's chart, built from the session's logged figure
 * decisions (lkslab/pypsa-app#495). One line per candidate plot (keyed by its
 * ledger row, since a decision's `f1…fN` aliases change every time) with its
 * value per decision, against two stepped bars: the fire bar the top plot
 * had to beat and the bar a plot needs to reach the chat as a card. A fired
 * plot's point is filled for a chat card and a ring for the board only.
 * Skipped decisions (no provider, no candidates) are gaps. Each line keeps
 * one colour (`lineColors`), so the panel's plot list can show it too. The
 * panel draws the legend itself, wrapped onto rows, so the chart's own
 * legend only holds which lines are shown.
 */
import type { EChartsOption } from "@/components/chart"
import type { ChartTheme } from "@/components/chart"
import type { Schemas } from "@/lib/api/client"

export type FigureDecision = Schemas["FigureDecisionTrace"]
export type FigureCandidate = Schemas["FigureCandidateTrace"]

/** Lines shown at first; the rest wait unselected in the legend. */
export const SHOWN_LINES = 8
export const FIRE_BAR = "Fire bar"
export const REF_BAR = "Chat-card bar"

const SKIP_LABELS: Record<string, string> = {
  no_provider: "no decision model",
  provider_failed: "decision model failed",
  no_candidates: "no plots to rank",
  show_plots: "reply showed plots",
}

export function skipLabel(skipped: string): string {
  return SKIP_LABELS[skipped] ?? skipped.replaceAll("_", " ")
}

/** `T3` for a chat turn, `◆3` for a run or scope event, `S3` for a seed. */
export function decisionLabel(d: Pick<FigureDecision, "index" | "mode">): string {
  const mark = d.mode === "event" ? "◆" : d.mode === "seed" ? "S" : "T"
  return `${mark}${d.index}`
}

export interface RankingLine {
  rowId: string
  name: string
  peak: number
  /** Per decision: the candidate, or null where it was not one. */
  points: (FigureCandidate | null)[]
}

/** Every plot that was a candidate at least once, highest peak value first. */
export function rankingLines(decisions: FigureDecision[]): RankingLine[] {
  const lines = new Map<string, RankingLine>()
  decisions.forEach((decision, i) => {
    for (const candidate of decision.candidates) {
      let line = lines.get(candidate.row_id)
      if (!line) {
        line = { rowId: candidate.row_id, name: candidate.label, peak: -Infinity, points: decisions.map(() => null) }
        lines.set(candidate.row_id, line)
      }
      line.points[i] = candidate
      line.peak = Math.max(line.peak, candidate.value)
    }
  })
  const sorted = [...lines.values()].sort((a, b) => b.peak - a.peak || a.name.localeCompare(b.name))
  // the legend keys series by name; two rows with one label stay apart
  const seen = new Map<string, number>()
  for (const line of sorted) {
    const n = (seen.get(line.name) ?? 0) + 1
    seen.set(line.name, n)
    if (n > 1) line.name = `${line.name} #${n}`
  }
  return sorted
}

/**
 * The lines shown at first: plots that fired or led some decision come
 * before the rest (the lead is the one nearest its bar then), each group by
 * peak value, up to `SHOWN_LINES`.
 */
export function shownLines(lines: RankingLine[]): Set<string> {
  const led = (line: RankingLine) => line.points.some((p) => p != null && (p.rank === 1 || p.tier != null))
  const ordered = [...lines.filter(led), ...lines.filter((line) => !led(line))]
  return new Set(ordered.slice(0, SHOWN_LINES).map((line) => line.rowId))
}

/** Each line's colour by ledger row, from the categorical palette in peak order. */
export function lineColors(lines: RankingLine[], theme: ChartTheme): Map<string, string> {
  const palette = theme.categorical
  return new Map(lines.map((line, i) => [line.rowId, palette[i % palette.length]!]))
}

const fmt = (x: number | null | undefined) => (x == null ? "–" : x.toFixed(2))

export function headroom(candidate: FigureCandidate): number | null {
  return candidate.bar == null ? null : candidate.value - candidate.bar
}

function pointTooltip(line: RankingLine, decision: FigureDecision, c: FigureCandidate): string {
  const tier = c.tier === "ref" ? "fired: chat card" : c.tier === "board" ? "fired: board" : "not fired"
  const room = headroom(c)
  return [
    `<b>${line.name}</b> · ${decisionLabel(decision)}`,
    `value ${fmt(c.value)} · bar ${fmt(c.bar)}${room == null ? " (past the limit)" : ` · headroom ${room >= 0 ? "+" : ""}${fmt(room)}`}`,
    `rank ${c.rank} · ${tier}`,
    `relevance ${fmt(c.relevance)} · 1−P(none) ${fmt(1 - c.p_none)} · novelty ${fmt(c.novelty)}`,
    `stage fit ${fmt(c.stage_fit)} · inputs open ${fmt(c.inputs_open)} · entropy ${fmt(c.entropy)}`,
  ].join("<br/>")
}

function barTooltip(name: string, decision: FigureDecision, value: number | null): string {
  const terms = Object.entries(decision.terms)
    .filter(([, v]) => v !== 0)
    .map(([k, v]) => `${k} ${v >= 0 ? "+" : ""}${fmt(v)}`)
    .join(" · ")
  return [
    `<b>${name}</b> · ${decisionLabel(decision)}`,
    `${fmt(value)} = cost ${fmt(decision.cost)} + ${name === FIRE_BAR ? "delta + margin floor" : "tau_ref"}`,
    terms && `cost terms: ${terms}`,
  ]
    .filter(Boolean)
    .join("<br/>")
}

/** The y range: the bars run negative on an event (its breakpoint bonus). */
function yRange(decisions: FigureDecision[]): { min: number; max: number } {
  const values = decisions.flatMap((d) => [d.fire_bar, d.ref_bar, ...d.candidates.map((c) => c.value)])
  const finite = values.filter((v): v is number => v != null)
  const lo = Math.min(0, ...finite)
  const hi = Math.max(1, ...finite)
  return { min: Math.floor(lo * 10) / 10, max: Math.ceil(hi * 10) / 10 }
}

/** Which lines are shown, by name: the `shownLines` default, then the viewer's toggles. */
export function selectedLines(lines: RankingLine[], toggled: Record<string, boolean> = {}): Record<string, boolean> {
  const shown = shownLines(lines)
  return Object.fromEntries(lines.map((line) => [line.name, toggled[line.name] ?? shown.has(line.rowId)]))
}

export function rankingOption(
  decisions: FigureDecision[],
  theme: ChartTheme,
  toggled: Record<string, boolean> = {},
): EChartsOption {
  const lines = rankingLines(decisions)
  const byId = new Map(lines.map((line) => [line.rowId, line]))
  const categories = decisions.map((d) => (d.skipped ? `${decisionLabel(d)}\n${skipLabel(d.skipped)}` : decisionLabel(d)))
  const colors = lineColors(lines, theme)
  const selected = selectedLines(lines, toggled)
  const bar = (name: string, pick: (d: FigureDecision) => number | null, type: "dashed" | "dotted", color: string) => ({
    type: "line" as const,
    name,
    step: "middle" as const,
    symbol: "none",
    z: 1,
    lineStyle: { type, width: 1.5, color },
    itemStyle: { color },
    tooltip: { show: false },
    data: decisions.map((d) => pick(d)),
  })
  return {
    animation: false,
    color: theme.categorical,
    grid: { left: 48, right: 16, top: 16, bottom: 40 },
    legend: { show: false, selected },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "line" },
      // the axis tooltip's params are the series the legend shows now
      formatter: (params: unknown) => {
        const list = (Array.isArray(params) ? params : [params]) as { dataIndex: number; seriesId?: string }[]
        const at = list[0]?.dataIndex
        const decision = at == null ? undefined : decisions[at]
        if (at == null || !decision) return ""
        if (decision.skipped) return `<b>${decisionLabel(decision)}</b> · skipped: ${skipLabel(decision.skipped)}`
        const shown = list.flatMap((p) => {
          const line = byId.get(p.seriesId ?? "")
          const point = line?.points[at]
          return line && point ? [pointTooltip(line, decision, point)] : []
        })
        return [
          barTooltip(FIRE_BAR, decision, decision.fire_bar),
          barTooltip(REF_BAR, decision, decision.ref_bar),
          ...shown,
        ].join("<br/><br/>")
      },
      confine: true,
    },
    xAxis: { type: "category", data: categories, boundaryGap: true },
    yAxis: { type: "value", name: "value", ...yRange(decisions) },
    series: [
      bar(FIRE_BAR, (d) => d.fire_bar, "dashed", theme.ink),
      bar(REF_BAR, (d) => d.ref_bar, "dotted", theme.muted),
      ...lines.map((line) => ({
        type: "line" as const,
        id: line.rowId,
        name: line.name,
        z: 2,
        connectNulls: false,
        showAllSymbol: true,
        lineStyle: { width: 1.5, color: colors.get(line.rowId) },
        itemStyle: { color: colors.get(line.rowId) },
        data: line.points.map((c) =>
          c == null
            ? null
            : {
                value: c.value,
                symbol: c.tier === "board" ? "emptyCircle" : "circle",
                symbolSize: c.tier ? 10 : 4,
              },
        ),
      })),
    ],
  }
}
