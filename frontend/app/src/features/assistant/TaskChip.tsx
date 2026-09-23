import type { TaskRefPart } from "@/lib/api/client"
import { MonitorChip } from "@/components/MonitorChip"
import { OutcomeDot } from "@/components/run-status"
import { formatDuration } from "@/lib/format"
import { OUTCOME_LABEL } from "@/lib/monitor-status"

/**
 * A watched background task's settled outcome, inline in the parent's event
 * stream. No click target - unlike a run or subagent there is nowhere else to
 * send the reader, so the task id only shows as the chip's title.
 */
export function TaskChip({ part }: { part: TaskRefPart }) {
  return (
    <MonitorChip
      dot={<OutcomeDot status={part.status} />}
      name={part.name}
      label={OUTCOME_LABEL[part.status]}
      duration={part.finished_at ? formatDuration(part.started_at, part.finished_at) : null}
      detail={part.error}
      title={part.task_id}
    />
  )
}
