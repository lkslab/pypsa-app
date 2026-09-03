/**
 * A semantic view of the config knobs that differ from the workflow's stock
 * defaults, anchored to the base sha they were computed against. Shared by the
 * run detail Config tab (frozen snapshot) and the workspace Changes tab (live
 * tree). The two differ only in which hook feeds the deviations in.
 */
import { GitCompareArrows } from "lucide-react"
import type { ConfigDeviation } from "@/lib/api/client"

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
          <div className="p-6 text-sm text-muted-foreground">
            No deviations from stock defaults.
          </div>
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
