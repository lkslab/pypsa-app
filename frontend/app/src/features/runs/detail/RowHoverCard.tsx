import type { ReactElement } from "react"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card"
import { formatMb, formatSeconds } from "@/lib/format"
import { rowAggregate, type TimelineRow } from "./timeline-model"

/** A row label's hover card: the row's rule aggregates, shown on hover only. */
export function RowHoverCard({
  row,
  now,
  children,
}: {
  row: TimelineRow
  now: number
  children: ReactElement
}) {
  const agg = rowAggregate(row, now)
  const facts: [string, string][] = [
    ["Jobs", String(agg.jobs)],
    ["Cached", String(agg.cached)],
    ["Failed", String(agg.failed)],
    ["Wall max", formatSeconds(agg.wallMaxSeconds)],
    ["Peak memory", formatMb(agg.peakRssMb)],
    ["Rules", String(agg.rules)],
  ]
  return (
    <HoverCard>
      <HoverCardTrigger delay={150} closeDelay={100} render={children} />
      <HoverCardContent side="right" align="start" className="w-56" data-testid="row-hover-card">
        <span className="truncate font-mono text-xs font-medium">{row.label}</span>
        <dl className="flex flex-col gap-1 text-xs">
          {facts.map(([name, value]) => (
            <div key={name} className="flex justify-between gap-4">
              <dt className="text-muted-foreground">{name}</dt>
              <dd className="text-right tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </HoverCardContent>
    </HoverCard>
  )
}
