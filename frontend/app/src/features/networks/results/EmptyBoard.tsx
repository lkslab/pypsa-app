/**
 * A Results section with nothing drawn yet: the catalogue plots this network
 * can show, each with the question it answers, so the reader knows what to
 * ask for. The plots the network cannot draw sit behind a fold with their
 * reasons. No call to action: a figure arrives through the chat or the
 * assistant's own pick, never from a button here (lkslab/pypsa-app#495).
 */
import { ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import type { LedgerRow } from "@/lib/api/client"

export function EmptyBoard({ rows }: { rows: readonly LedgerRow[] }) {
  const available = rows.filter((r) => r.available)
  const unavailable = rows.filter((r) => !r.available)
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h2 className="text-sm font-medium">No figures yet</h2>
        <p className="text-sm text-muted-foreground">
          Ask the assistant for any of these plots, or wait for the ones it picks for you.
        </p>
      </div>
      <ul className="flex flex-col gap-3">
        {available.map((row) => (
          <li key={row.row_id} className="flex flex-col">
            <span className="text-sm">{row.plot.name}</span>
            <span className="text-xs text-muted-foreground">{row.plot.role}</span>
          </li>
        ))}
      </ul>
      {unavailable.length > 0 && (
        <Collapsible>
          <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="group/fold -ml-3" />}>
            <ChevronRight className="size-3.5 transition-transform group-aria-expanded/fold:rotate-90" />
            {unavailable.length} not available
          </CollapsibleTrigger>
          <CollapsibleContent>
            <ul className="flex flex-col gap-2 pt-2">
              {unavailable.map((row) => (
                <li key={row.row_id} className="flex flex-col">
                  <span className="text-sm text-muted-foreground">{row.plot.name}</span>
                  <span className="text-xs text-muted-foreground">{row.reason ?? "Not available for this network."}</span>
                </li>
              ))}
            </ul>
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  )
}
