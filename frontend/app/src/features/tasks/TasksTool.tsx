/**
 * The caller's own queued tasks merged with the shell's non-terminal runs,
 * newest first. Cancel opens the shared confirm dialogs.
 */
import { Ban, CheckCircle2, Eye, Loader2, XCircle } from "lucide-react"
import { Link } from "react-router"
import { ScrollArea } from "@/components/ui/scroll-area"
import { DateTime } from "@/components/date-time"
import { Empty as PanelEmpty } from "@/components/list-rows"
import { RunStatusBadge } from "@/components/run-status"
import { projectPath } from "@/lib/open"
import { isRunningTaskState, isTerminalRun, useActiveRunSummaries, useTasks } from "@/lib/api/queries"
import type { RunSummary, TaskListItem } from "@/lib/api/client"
import { showDialog } from "@/stores/dialogs"
import { useAuth } from "@/stores/auth"

/** Timestamp and the watched mark, kept on one line and never squeezed, so a
 * task row and a run row line their trailing meta up the same way. */
function RowMeta({ at, monitored }: { at: string; monitored: boolean }) {
  return (
    <div className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
      <span className="whitespace-nowrap">
        <DateTime value={at} />
      </span>
      {monitored && (
        <Eye className="size-3 shrink-0" aria-label="Watched by the assistant" />
      )}
    </div>
  )
}

/** Cancel affordance shown while a row is still live. */
function CancelButton({ label, onCancel }: { label: string; onCancel: () => void }) {
  return (
    <button
      type="button"
      aria-label={label}
      className="shrink-0 text-muted-foreground hover:text-foreground"
      onClick={onCancel}
    >
      <Ban className="size-4" />
    </button>
  )
}

function TaskRow({ task }: { task: TaskListItem }) {
  const running = isRunningTaskState(task.state)

  return (
    <div className="flex items-center gap-3 border-b px-3 py-2 text-sm last:border-b-0">
      {running ? (
        <Loader2 className="size-4 shrink-0 animate-spin text-primary" />
      ) : task.state === "SUCCESS" ? (
        <CheckCircle2 className="size-4 shrink-0 text-success" />
      ) : (
        <XCircle className="size-4 shrink-0 text-destructive" />
      )}
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium">{task.label}</div>
        {task.state === "FAILURE" && task.error && (
          <div className="truncate text-xs text-destructive">{task.error}</div>
        )}
      </div>
      <RowMeta at={task.created_at} monitored={task.monitored} />
      {running && (
        <CancelButton
          label="Cancel task"
          onCancel={() => showDialog({ kind: "cancelTask", id: task.task_id, label: task.label })}
        />
      )}
    </div>
  )
}

function RunRow({ run }: { run: RunSummary }) {
  const label = run.configfile ?? run.workflow
  const live = !isTerminalRun(run.status)

  return (
    <div className="flex items-center gap-3 border-b px-3 py-2 text-sm last:border-b-0">
      <Link
        to={projectPath(run.project_id, { kind: "run", runId: run.id })}
        className="flex min-w-0 flex-1 items-center gap-3"
      >
        <span className="shrink-0">
          <RunStatusBadge status={run.status} />
        </span>
        <span className="min-w-0 flex-1 truncate font-medium">{label}</span>
        <RowMeta at={run.created_at} monitored={run.monitored} />
      </Link>
      {live && (
        <CancelButton
          label="Cancel run"
          onCancel={() => showDialog({ kind: "cancelRun", id: run.id, label })}
        />
      )}
    </div>
  )
}

type Entry =
  | { type: "task"; created_at: string; item: TaskListItem }
  | { type: "run"; created_at: string; item: RunSummary }

export default function TasksTool() {
  const tasks = useTasks().data?.data ?? []
  const runsEnabled = useAuth().runsEnabled
  const runs = (useActiveRunSummaries(runsEnabled) ?? []).filter((r) => !isTerminalRun(r.status))

  const entries: Entry[] = [
    ...tasks.map((item): Entry => ({ type: "task", created_at: item.created_at, item })),
    ...runs.map((item): Entry => ({ type: "run", created_at: item.created_at, item })),
  ].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())

  return (
    <ScrollArea className="h-full">
      {entries.length === 0 ? (
        <PanelEmpty>No tasks yet.</PanelEmpty>
      ) : (
        entries.map((e) =>
          e.type === "task" ? (
            <TaskRow key={e.item.task_id} task={e.item} />
          ) : (
            <RunRow key={e.item.id} run={e.item} />
          ),
        )
      )}
    </ScrollArea>
  )
}
