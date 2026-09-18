import { ExternalLink } from "lucide-react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { ScrollArea } from "@/components/ui/scroll-area"
import { WorkdirTree } from "@/features/projects"
import { projectPath } from "@/lib/open"

export function OutputsTab({
  projectId,
  runId,
  networks,
  live,
  canPromote,
}: {
  projectId: string
  runId: string
  networks: { id: string; name?: string | null; filename: string }[]
  live: boolean
  /** The run's own role gate, so a viewer's promote call never fires. */
  canPromote: boolean
}) {
  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {networks.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Promoted networks</div>
            <div className="flex flex-col gap-1">
              {networks.map((n) => (
                <div key={n.id} className="flex items-center gap-2 border-b py-1.5 last:border-b-0">
                  <span className="truncate">{n.name || n.filename}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    render={<Link to={projectPath(projectId, { kind: "network", networkId: n.id })} />}
                  >
                    <ExternalLink className="size-3.5" />
                    Open
                  </Button>
                </div>
              ))}
            </div>
          </div>
        )}
        <div>
          <div className="mb-2 text-sm font-medium">Workdir files</div>
          <WorkdirTree projectId={projectId} live={live} runId={runId} canPromote={canPromote} />
        </div>
      </div>
    </ScrollArea>
  )
}
