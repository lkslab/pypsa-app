import { CircleAlert, Copy, ExternalLink } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import type { RunJob, RunResponse } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { formatSeconds } from "@/lib/format"
import { causeClassBadge, formatWildcards, jobDurationNow, jobLogHref } from "./jobs-model"

/**
 * Why a run failed, shown on the Overview section. Reads straight off the
 * already-fetched run: `failed_job` names the rule Snakemake was running,
 * `error` is a looser reason (e.g. the workflow never got that far), and
 * neither means the run died without reporting why. `job` is the matching
 * `run_jobs` row (for its start/finish times), undefined while that query is
 * still loading or when the job is not among the rows fetched yet.
 */
export function FailureBanner({
  run,
  job,
  onOpenLogs,
  onShowJob,
}: {
  run: RunResponse
  job: RunJob | undefined
  onOpenLogs: () => void
  onShowJob: (snakemakeJobId: number) => void
}) {
  const { failed_job: failedJob, error } = run

  if (!failedJob && !error) {
    return (
      <div className="flex shrink-0 items-center gap-2 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm">
          This run failed without reporting a rule error. The reason is usually near the end of the
          log.
        </span>
        <Button
          variant="outline"
          size="xs"
          className="ml-auto h-8 md:h-6"
          onClick={onOpenLogs}
        >
          View logs
        </Button>
      </div>
    )
  }

  const wildcardEntries = failedJob?.wildcards ? Object.entries(failedJob.wildcards) : []
  const wildcards = failedJob ? formatWildcards(failedJob.wildcards) : null
  const text = failedJob
    ? [`rule: ${failedJob.rule}`, wildcards ? `wildcards: ${wildcards}` : undefined, failedJob.error_message]
        .filter(Boolean)
        .join("\n")
    : (error ?? "")
  const copy = () => copyToClipboard(text)

  // "after" needs a matching job row with a start time; "job N of total" only
  // needs the failed_job summary and the run's own total.
  const duration = job ? jobDurationNow(job) : null
  const contextLine = [
    duration !== null ? `after ${formatSeconds(duration)}` : undefined,
    failedJob && run.total_job_count
      ? `job ${failedJob.snakemake_job_id} of ${run.total_job_count}`
      : undefined,
  ]
    .filter(Boolean)
    .join(" · ")

  const causeBadge = causeClassBadge(failedJob?.cause_class)
  const tracebackLines = failedJob?.traceback ? failedJob.traceback.split("\n").length : 0

  return (
    <div className="shrink-0 border-b border-destructive/40 bg-destructive/10 px-4 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <CircleAlert className="size-4 shrink-0 text-destructive" />
        <span className="text-sm font-medium">
          {failedJob ? (
            <>
              Rule <span className="font-mono">{failedJob.rule}</span> failed
            </>
          ) : (
            "This run failed"
          )}
        </span>
        {causeBadge && <Badge variant={causeBadge.variant}>{causeBadge.label}</Badge>}
        <div className="ml-auto flex flex-wrap items-center justify-end gap-1">
          <Button variant="outline" size="xs" className="h-8 md:h-6" onClick={copy}>
            <Copy className="size-3" />
            Copy error
          </Button>
          {failedJob?.log_path && (
            <Button
              variant="outline"
              size="xs"
              className="h-8 md:h-6"
              render={<a href={jobLogHref(run.id, failedJob.log_path)} target="_blank" rel="noopener" />}
            >
              <ExternalLink className="size-3" />
              Open log
            </Button>
          )}
          {failedJob && (
            <Button
              variant="outline"
              size="xs"
              className="h-8 md:h-6"
              onClick={() => onShowJob(failedJob.snakemake_job_id)}
            >
              Show job
            </Button>
          )}
          <Button
            variant="outline"
            size="xs"
            className="h-8 md:h-6"
            onClick={onOpenLogs}
          >
            View logs
          </Button>
        </div>
      </div>
      {failedJob ? (
        <div className="mt-1.5 space-y-1 text-sm">
          {wildcardEntries.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {wildcardEntries.map(([k, v]) => (
                <Badge key={k} variant="outline">
                  <span className="font-mono">
                    {k}={String(v)}
                  </span>
                </Badge>
              ))}
            </div>
          )}
          {contextLine && <div className="text-xs text-muted-foreground">{contextLine}</div>}
          {failedJob.error_message && (
            <p className="font-mono text-xs">{failedJob.error_message}</p>
          )}
          {failedJob.traceback && (
            <Collapsible>
              <CollapsibleTrigger
                render={<Button variant="ghost" size="xs" className="px-1" />}
              >
                Show traceback ({tracebackLines} lines)
              </CollapsibleTrigger>
              <CollapsibleContent>
                <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
                  {failedJob.traceback}
                </pre>
              </CollapsibleContent>
            </Collapsible>
          )}
        </div>
      ) : (
        <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
          {text}
        </pre>
      )}
    </div>
  )
}
