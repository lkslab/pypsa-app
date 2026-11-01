import type { CloneRefPart } from "@/lib/api/client"
import { MonitorChip } from "@/components/MonitorChip"
import { OutcomeDot } from "@/components/run-status"
import { formatDuration } from "@/lib/format"
import { OUTCOME_LABEL } from "@/lib/monitor-status"

/**
 * A watched workflow clone's settled outcome, inline in the parent's event
 * stream. The chip links the project the clone ran for.
 */
export function CloneChip({ part }: { part: CloneRefPart }) {
  return (
    <MonitorChip
      to={`/projects/${part.project_id}`}
      dot={<OutcomeDot status={part.status} />}
      name={part.name}
      label={OUTCOME_LABEL[part.status]}
      duration={part.finished_at ? formatDuration(part.started_at, part.finished_at) : null}
      detail={part.error}
    />
  )
}
