import { ExternalLink } from "lucide-react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { ScrollArea } from "@/components/ui/scroll-area"
import { DetailSkeleton } from "@/components/skeletons"
import { WorkdirTree } from "@/features/projects"
import { useProjectNetworks } from "@/lib/api/queries"
import { tabHref } from "@/workspace"

export function OutputsTab({
  projectId,
  runId,
  live,
}: {
  projectId: string
  runId: string
  live: boolean
}) {
  const { data: listing, isPending } = useProjectNetworks(projectId)
  if (isPending) return <DetailSkeleton />
  const networks = (listing?.data ?? []).filter((n) => n.run_id === runId && n.state === "ready")
  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {networks.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Networks from this run</div>
            <div className="flex flex-col gap-1">
              {networks.map((n) => (
                <div
                  key={n.path}
                  className="flex items-center gap-2 border-b py-1.5 last:border-b-0"
                >
                  <span className="truncate">{n.name}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    render={<Link to={tabHref({ kind: "network", path: n.path, projectId })} />}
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
          {/* The tree lists the project's files as they are now, not this run's. */}
          <div className="mb-2 text-sm font-medium">
            Project files{" "}
            <span className="font-normal text-muted-foreground">current files of the project</span>
          </div>
          <WorkdirTree projectId={projectId} live={live} />
        </div>
      </div>
    </ScrollArea>
  )
}
