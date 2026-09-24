import { ChevronDown } from "lucide-react"
import { EmbedCard } from "@/components/embed-card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { formatFieldValue, type SubagentEnvelope } from "./subagent"

/** One `key: value` line per field, shared by the output card and the dispatch
 * input event - the only two places a subagent's plain-object fields render. */
export function FieldLines({ fields }: { fields: Record<string, unknown> }) {
  return (
    <>
      {Object.entries(fields).map(([key, value]) => (
        <span key={key}>
          {key}: {formatFieldValue(value)}
        </span>
      ))}
    </>
  )
}

/**
 * A subagent's own turn result, the brief card its output ends on: a plain
 * summary on top, every output field folded underneath as `key: value` lines.
 * Renders nothing on an error envelope or a null output - the error surfaces
 * through the turn's own error state instead.
 */
export function OutputCard({ envelope }: { envelope: SubagentEnvelope }) {
  if (envelope.error !== null || envelope.output === null) return null

  const { output } = envelope
  const summary = typeof output === "string" ? output : typeof output.summary === "string" ? output.summary : null
  const fields = typeof output === "string" ? {} : output
  const entries = Object.entries(fields)

  if (!summary && entries.length === 0) return null

  return (
    <EmbedCard className="flex flex-col gap-1 p-2" data-slot="subagent-output-card">
      {summary && <p className="text-sm">{summary}</p>}
      {entries.length > 0 && (
        <Collapsible>
          <CollapsibleTrigger className="group/output-card flex items-center gap-1 text-xs text-muted-foreground outline-none hover:text-foreground">
            Details
            <ChevronDown className="size-3 shrink-0 transition-transform group-data-[panel-open]/output-card:rotate-180" />
          </CollapsibleTrigger>
          <CollapsibleContent className="flex flex-col gap-0.5 pt-1 pl-1 font-mono text-2xs text-muted-foreground">
            <FieldLines fields={fields} />
          </CollapsibleContent>
        </Collapsible>
      )}
    </EmbedCard>
  )
}
