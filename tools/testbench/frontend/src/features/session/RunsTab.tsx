/**
 * The session page's Runs & figures tab, showing the turns' run refs as a
 * status table (a run's message link selects that turn, back on the page's
 * shared `selectedTurn` state) and their stored figures as a preview grid.
 */
import { Badge } from "@/components/ui/badge"
import type { SessionFigure, SessionRun } from "@/lib/api/client"
import { useFigures, useRuns } from "@/lib/api/queries"

interface RunsTabProps {
  sessionId: string
  onSelectTurn: (messageId: string) => void
}

/** One vocabulary for run state, mirroring the app frontend's `RUN_STATUS_LABEL`. */
const RUN_STATUS_LABEL: Record<string, string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
  CRASHED: "Error",
}

/** `status` is null when the app's run detail was unavailable. */
function runStatusLabel(status: string | null): string {
  if (status === null) return "Unknown"
  return RUN_STATUS_LABEL[status] ?? status
}

function FigureTile({ sessionId, figure }: { sessionId: string; figure: SessionFigure }) {
  const src = `/api/sessions/${sessionId}/figures/${figure.figure_id}`
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border p-2">
      {figure.href ? (
        <a href={figure.href} target="_blank" rel="noreferrer" className="text-sm underline underline-offset-2">
          open chart in the app
        </a>
      ) : figure.media_type.startsWith("image/") ? (
        <img src={src} alt={figure.name} className="aspect-video w-full rounded-md object-cover" />
      ) : (
        <a href={src} target="_blank" rel="noreferrer" className="text-sm underline underline-offset-2">
          {figure.name}
        </a>
      )}
      <span className="text-sm font-medium">{figure.name}</span>
      {figure.caption && <span className="text-xs text-muted-foreground">{figure.caption}</span>}
    </div>
  )
}

export function RunsTab({ sessionId, onSelectTurn }: RunsTabProps) {
  const { data: runs } = useRuns(sessionId)
  const { data: figures } = useFigures(sessionId)

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 overflow-auto p-4">
      {!runs || runs.length === 0 ? (
        <p className="text-sm text-muted-foreground">No runs yet.</p>
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-muted-foreground">
              <th className="pb-2 font-medium">Name</th>
              <th className="pb-2 font-medium">Status</th>
              <th className="pb-2 font-medium">Turn</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run: SessionRun) => (
              <tr key={run.run_id} className="border-b border-border">
                <td className="py-1.5">{run.name}</td>
                <td className="py-1.5">
                  <Badge variant="outline">{runStatusLabel(run.status)}</Badge>
                </td>
                <td className="py-1.5">
                  <button
                    type="button"
                    onClick={() => onSelectTurn(run.message_id)}
                    className="text-sm underline underline-offset-2 hover:text-foreground"
                  >
                    view turn
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {!figures || figures.length === 0 ? (
        <p className="text-sm text-muted-foreground">No figures yet.</p>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {figures.map((figure) => (
            <FigureTile key={figure.figure_id} sessionId={sessionId} figure={figure} />
          ))}
        </div>
      )}
    </div>
  )
}
