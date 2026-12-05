/**
 * A semantic view of the config knobs that differ from the workflow's stock
 * defaults, anchored to the base sha they were computed against, for the run
 * detail Config tab.
 */
import { GitCompareArrows } from "lucide-react"
import type { ConfigDeviation } from "@/lib/api/types"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"

/** Config values are arbitrary YAML leaves, rendered as compact JSON. */
function renderValue(value: unknown): string {
  if (value === undefined) return "—"
  return JSON.stringify(value)
}

export function ConfigDeviations({
  deviations,
  baseSha,
}: {
  deviations: ConfigDeviation[]
  baseSha: string
}) {
  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs text-muted-foreground">
        <GitCompareArrows className="size-3.5" />
        <span className="font-mono">{baseSha.slice(0, 8)}</span>
        <span>
          <span className="tabular-nums">{deviations.length}</span>{" "}
          {deviations.length === 1 ? "deviation" : "deviations"} from defaults
        </span>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {deviations.length === 0 ? (
          <Empty className="flex-none border-0">
            <EmptyHeader>
              <EmptyTitle>No deviations</EmptyTitle>
              <EmptyDescription>This run uses the stock defaults.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          deviations.map((d) => (
            <div key={d.path} className="border-b px-3 py-1.5 text-xs last:border-b-0">
              <div className="font-mono font-medium">{d.path}</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono">
                <span className="text-muted-foreground line-through">{renderValue(d.default)}</span>
                <span className="text-muted-foreground">→</span>
                <span className="font-medium text-foreground">{renderValue(d.current)}</span>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  )
}
