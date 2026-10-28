/**
 * How the figure ranker scored each candidate plot in one session, decision
 * by decision: the chart from `figure-ranking.ts`, then the picked decision
 * (the latest until a click on the chart picks another) with its cost terms
 * and every candidate's value against its bar, each plot marked in its
 * line's colour. The legend sits under the chart as wrapped rows of plots
 * (a click shows or hides a line), so every plot is in view at once.
 * Refreshes when a turn ends, since a turn logs its decision before it does.
 */
import { useMemo, useState, type CSSProperties } from "react"
import { ChartLine } from "lucide-react"
import { EChart, type ECharts } from "@/components/chart"
import { applyHouseStyle } from "@/components/chart/house-style"
import { EmptyList, ErrorState } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import { useFigureDecisions } from "@/lib/api/queries"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/stores/theme"
import {
  FIRE_BAR,
  REF_BAR,
  decisionLabel,
  headroom,
  lineColors,
  rankingLines,
  rankingOption,
  selectedLines,
  skipLabel,
  type FigureCandidate,
  type FigureDecision,
  type RankingLine,
} from "./figure-ranking"

const fmt = (x: number | null | undefined) => (x == null ? "–" : x.toFixed(2))

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <div className="px-3 pt-3 pb-1 text-xs font-medium text-muted-foreground">{children}</div>
}

function TierBadge({ tier }: { tier: FigureCandidate["tier"] }) {
  if (!tier) return null
  return (
    <span
      className={cn(
        "rounded-sm px-1 text-2xs",
        tier === "ref" ? "bg-chart-1/15 text-chart-1" : "bg-chart-3/15 text-chart-3",
      )}
    >
      {tier === "ref" ? "chat card" : "board"}
    </span>
  )
}

/** A line's colour, square like the house legend's swatches. */
function Swatch({ color, className }: { color: string | undefined; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn("inline-block size-2.5 shrink-0 rounded-xs bg-(--swatch)", className)}
      style={{ "--swatch": color } as CSSProperties}
    />
  )
}

/** The bars' key and every plot's line, wrapped onto rows; a plot toggles its line. */
function Legend({
  lines,
  colors,
  selected,
  onToggle,
}: {
  lines: RankingLine[]
  colors: Map<string, string>
  selected: Record<string, boolean>
  onToggle: (name: string) => void
}) {
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1 px-3 pb-2 text-2xs">
      <span className="flex items-center gap-1 text-muted-foreground">
        <span aria-hidden className="w-4 border-t-2 border-dashed border-foreground" />
        {FIRE_BAR}
      </span>
      <span className="flex items-center gap-1 text-muted-foreground">
        <span aria-hidden className="w-4 border-t-2 border-dotted border-muted-foreground" />
        {REF_BAR}
      </span>
      {lines.map((line) => {
        const on = selected[line.name] ?? false
        return (
          <button
            key={line.rowId}
            type="button"
            aria-pressed={on}
            title={on ? "Hide this line" : "Show this line"}
            onClick={() => onToggle(line.name)}
            className={cn("flex items-center gap-1 text-left hover:text-foreground", !on && "text-muted-foreground/60")}
          >
            <Swatch color={colors.get(line.rowId)} className={cn(!on && "opacity-30")} />
            {line.name}
          </button>
        )
      })}
    </div>
  )
}

function DecisionDetail({ decision, colors }: { decision: FigureDecision; colors: Map<string, string> }) {
  const facts = [decision.mode, decision.provider, decision.stage].filter(Boolean).join(" · ")
  return (
    <div className="flex flex-col">
      <SectionTitle>
        {decisionLabel(decision)} · {facts}
        {decision.model_cost != null && ` · $${decision.model_cost.toFixed(4)}`}
      </SectionTitle>
      {decision.skipped ? (
        <EmptyList>Skipped: {skipLabel(decision.skipped)}.</EmptyList>
      ) : (
        <>
          <div className="flex flex-wrap gap-1 px-3 pb-2 font-mono text-2xs text-muted-foreground">
            <span>cost {fmt(decision.cost)} =</span>
            {Object.entries(decision.terms)
              .filter(([, v]) => v !== 0)
              .map(([k, v]) => (
                <span key={k} className="rounded-sm bg-muted px-1">
                  {k} {v >= 0 ? "+" : ""}
                  {fmt(v)}
                </span>
              ))}
            <span>
              · fire bar {fmt(decision.fire_bar)} · chat-card bar {fmt(decision.ref_bar)} · up to {decision.k}
            </span>
          </div>
          <table className="mx-3 mb-3 text-xs tabular-nums">
            <thead className="text-2xs text-muted-foreground">
              <tr className="text-left">
                <th className="pr-2 font-normal">#</th>
                <th className="pr-2 font-normal">Plot</th>
                <th className="pr-2 text-right font-normal">value</th>
                <th className="pr-2 text-right font-normal">bar</th>
                <th className="pr-2 text-right font-normal">headroom</th>
                <th className="font-normal" />
              </tr>
            </thead>
            <tbody>
              {decision.candidates.map((c) => {
                const room = headroom(c)
                return (
                  <tr key={c.row_id} title={c.row_id}>
                    <td className="pr-2 text-muted-foreground">{c.rank}</td>
                    <td className="w-full max-w-0 truncate pr-2">
                      <Swatch color={colors.get(c.row_id)} className="mr-1.5 align-middle" />
                      {c.label}
                    </td>
                    <td className="pr-2 text-right">{fmt(c.value)}</td>
                    <td className="pr-2 text-right text-muted-foreground">{fmt(c.bar)}</td>
                    <td className={cn("pr-2 text-right", room != null && room > 0 ? "text-chart-3" : "text-muted-foreground")}>
                      {room == null ? "–" : `${room >= 0 ? "+" : ""}${fmt(room)}`}
                    </td>
                    <td>
                      <TierBadge tier={c.tier} />
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </>
      )}
    </div>
  )
}

export function FigureRankingPanel({ sessionId }: { sessionId: string }) {
  const { data: decisions, isLoading, error, refetch } = useFigureDecisions(sessionId)
  const isDark = useIsDark()
  const [picked, setPicked] = useState<number | null>(null)
  const [toggled, setToggled] = useState<Record<string, boolean>>({})
  const chart = useMemo(() => {
    if (!decisions?.length) return null
    const theme = chartTheme(isDark)
    const lines = rankingLines(decisions)
    const option = rankingOption(decisions, theme, toggled)
    applyHouseStyle(option as Record<string, unknown>, theme)
    return { option, lines, colors: lineColors(lines, theme), selected: selectedLines(lines, toggled) }
  }, [decisions, isDark, toggled])

  // a click anywhere over a decision's column picks it
  const bindClicks = (chart: ECharts | null) => {
    chart?.getZr().on("click", (e) => {
      const [x] = chart.convertFromPixel({ gridIndex: 0 }, [e.offsetX, e.offsetY]) as number[]
      if (Number.isFinite(x)) setPicked(Math.round(x))
    })
  }

  if (isLoading)
    return (
      <div className="flex justify-center py-6">
        <Spinner />
      </div>
    )
  if (error) return <ErrorState error={error} onRetry={() => void refetch()} className="p-3" />
  if (!decisions?.length || !chart)
    return (
      <EmptyList>
        <ChartLine className="mb-2 size-5" />
        No figure decisions yet. The ranker runs on a turn once the project has a solved network or drawable input
        plots.
      </EmptyList>
    )

  const current = decisions[picked != null && picked < decisions.length ? picked : decisions.length - 1]!
  return (
    <div className="h-full min-h-0 overflow-y-auto">
      <SectionTitle>Plot value per decision ({decisions.length})</SectionTitle>
      <div className="h-80 px-2">
        {/* the legend is the Legend below, not EChart's one-row band */}
        <EChart option={chart.option} onInit={bindClicks} layout={false} />
      </div>
      <Legend
        lines={chart.lines}
        colors={chart.colors}
        selected={chart.selected}
        onToggle={(name) => setToggled((t) => ({ ...t, [name]: !chart.selected[name] }))}
      />
      <DecisionDetail decision={current} colors={chart.colors} />
    </div>
  )
}
