import { ExternalLink } from "lucide-react"
import { Link } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { ScrollArea } from "@/components/ui/scroll-area"
import { DetailSkeleton } from "@/components/skeletons"
import { isTerminalRun, useProjectNetworks, useRunJobs } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import { RunStatusBadge } from "@/components/run-status"
import { tabHref } from "@/workspace"
import { FailureBanner } from "./FailureBanner"
import { RunMetaLine } from "./RunMetaLine"
import { StatTiles } from "./StatTiles"

/**
 * The landing section. The run's metadata line, a collect notice when paths
 * were skipped, the failure reason when failed, the run's headline stats and
 * networks it produced, so a finished run explains itself before the viewer
 * goes hunting through the other sections.
 */
export function OverviewTab({
  run,
  projectName,
  onOpenSection,
  onShowJob,
}: {
  run: RunResponse
  projectName: string | undefined
  onOpenSection: () => void
  onShowJob: (snakemakeJobId: number) => void
}) {
  const failed = run.status === "FAILED" || run.status === "CRASHED"
  const terminal = isTerminalRun(run.status)
  const { data: jobs, isPending: jobsPending } = useRunJobs(run.id, !terminal)
  const { data: listing, isPending: networksPending } = useProjectNetworks(run.project_id)
  const networks = (listing?.data ?? []).filter((n) => n.run_id === run.id && n.state === "ready")
  const failedJob = run.failed_job
  const job = failedJob
    ? jobs?.jobs?.find((j) => j.snakemake_job_id === failedJob.snakemake_job_id)
    : undefined

  if (jobsPending || networksPending) return <DetailSkeleton />

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {run.cancelling && !terminal && (
          <div>
            <RunStatusBadge status={run.status} cancelling />
          </div>
        )}
        <RunMetaLine run={run} projectName={projectName} />
        {run.skipped_paths && run.skipped_paths.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Kept the project&apos;s newer copy</div>
            <div className="flex flex-wrap gap-1.5">
              {run.skipped_paths.map((path) => (
                <Badge key={path} variant="outline">
                  <span className="font-mono">{path}</span>
                </Badge>
              ))}
            </div>
          </div>
        )}
        {failed && (
          <FailureBanner run={run} job={job} onOpenLogs={onOpenSection} onShowJob={onShowJob} />
        )}
        <StatTiles run={run} jobs={jobs} />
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
                    render={
                      <Link
                        to={tabHref({ kind: "network", path: n.path, projectId: run.project_id })}
                      />
                    }
                  >
                    <ExternalLink className="size-3.5" />
                    Open
                  </Button>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </ScrollArea>
  )
}
