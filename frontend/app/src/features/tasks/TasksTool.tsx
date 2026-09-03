import { CheckCircle2, Loader2, Trash2, XCircle } from "lucide-react"
import { Progress } from "@/components/ui/progress"
import { ScrollArea } from "@/components/ui/scroll-area"
import { DateTime } from "@/components/date-time"
import { Empty as PanelEmpty, TitleAction } from "@/components/list-rows"
import { percentOf } from "@/lib/format"
import { isRunningTask, useTaskStore, type TaskEntry } from "@/stores/tasks"

function TaskRow({ task }: { task: TaskEntry }) {
  const running = isRunningTask(task.state)
  const pct = task.current != null && task.total ? percentOf(task.current, task.total) : null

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
        <div className="flex items-baseline gap-2">
          <span className="truncate font-medium">{task.label}</span>
          <span className="text-xs text-muted-foreground">
            <DateTime value={new Date(task.startedAt).toISOString()} />
          </span>
        </div>
        {task.message && <div className="truncate text-xs text-muted-foreground">{task.message}</div>}
        {task.error && <div className="truncate text-xs text-destructive">{task.error}</div>}
        {running && pct !== null && <Progress value={pct} className="mt-1 w-full" />}
      </div>
    </div>
  )
}

/** Panel-title action, rendered by the panel header that hosts this view. */
export function ClearFinishedTasks() {
  const clearFinished = useTaskStore((s) => s.clearFinished)
  return <TitleAction label="Clear finished tasks" icon={Trash2} onClick={clearFinished} />
}

export default function TasksTool() {
  const tasks = useTaskStore((s) => s.tasks)
  const entries = Object.values(tasks).sort((a, b) => b.startedAt - a.startedAt)

  return (
    <ScrollArea className="h-full">
      {entries.length === 0 ? (
        <PanelEmpty>No tasks yet.</PanelEmpty>
      ) : (
        entries.map((t) => <TaskRow key={t.id} task={t} />)
      )}
    </ScrollArea>
  )
}
