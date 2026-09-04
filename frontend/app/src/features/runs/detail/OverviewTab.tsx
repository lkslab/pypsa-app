import { ExternalLink } from "lucide-react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Progress } from "@/components/ui/progress"
import { percentOf } from "@/lib/format"
import type { useRun } from "@/lib/api/queries"
import { FailureBanner } from "./FailureBanner"

type Run = NonNullable<ReturnType<typeof useRun>["data"]>

/**
 * The landing section. Job progress, the failure reason when failed, imported
 * networks and a few output files, so a finished run explains itself before the
 * viewer goes hunting through the other sections.
 */
export function OverviewTab({
  run,
  runId,
  onOpenSection,
}: {
  run: Run
  runId: string
  onOpenSection: (id: string) => void
}) {
  const failed = run.status === "FAILED" || run.status === "CRASHED"

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {failed && (
          <FailureBanner
            runId={runId}
            onOpenWorkflow={() => onOpenSection("workflow")}
            onOpenLogs={() => onOpenSection("logs")}
          />
        )}
        <div className="flex flex-col items-start gap-1.5">
          <span className="text-xs text-muted-foreground">Progress</span>
          {run.total_job_count ? (
            <>
              <span className="text-2xl font-semibold tabular-nums">
                {run.jobs_finished ?? 0}/{run.total_job_count}
              </span>
              <Progress value={percentOf(run.jobs_finished, run.total_job_count)} className="w-48" />
              <span className="text-xs text-muted-foreground tabular-nums">
                {percentOf(run.jobs_finished, run.total_job_count)}%
              </span>
            </>
          ) : (
            <span className="text-2xl font-semibold tabular-nums">–</span>
          )}
        </div>
        {run.networks.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Imported networks</div>
            <div className="flex flex-col gap-1">
              {run.networks.map((n) => (
                <div key={n.id} className="flex items-center gap-2 border-b py-1.5 last:border-b-0">
                  <span className="truncate">{n.name || n.filename}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    render={<Link to={`/networks/${n.id}`} />}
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
