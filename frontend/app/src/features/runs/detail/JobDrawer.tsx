import type { ReactNode } from "react"
import { ExternalLink } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { DateTime } from "@/components/date-time"
import { RunStatusBadge } from "@/components/run-status"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import type { RunJob, RunResponse } from "@/lib/api/client"
import { formatMb, formatSeconds } from "@/lib/format"
import { formatWildcards, jobDurationNow, jobLogHref, requestedMb } from "./jobs-model"

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b py-1.5 text-sm last:border-b-0">
      <span className="text-muted-foreground">{label}</span>
      <span className="text-right">{children}</span>
    </div>
  )
}

/** A folded block of pre-formatted text, the pattern the failure banner uses for its traceback. */
function FoldedText({ trigger, text }: { trigger: string; text: string }) {
  return (
    <Collapsible>
      <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="h-6 px-1 text-xs" />}>
        {trigger}
      </CollapsibleTrigger>
      <CollapsibleContent>
        <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
          {text}
        </pre>
      </CollapsibleContent>
    </Collapsible>
  )
}

/** One job's detail, opened from a bar or a lane on the Jobs tab. */
export function JobDrawer({
  run,
  job,
  open,
  onClose,
}: {
  run: RunResponse
  job: RunJob | undefined
  open: boolean
  onClose: () => void
}) {
  if (!job) return null

  const wildcards = formatWildcards(job.wildcards)
  const tracebackLines = job.traceback ? job.traceback.split("\n").length : 0
  const noBenchmark = job.max_rss_mb === null || job.max_rss_mb === undefined

  return (
    <Sheet open={open} onOpenChange={(next) => { if (!next) onClose() }}>
      <SheetContent className="flex flex-col gap-0 overflow-y-auto">
        <SheetHeader>
          <SheetTitle className="font-mono">{job.rule}</SheetTitle>
          {wildcards && <SheetDescription>{wildcards}</SheetDescription>}
        </SheetHeader>
        <div className="flex flex-col px-4">
          <Row label="Status">
            <RunStatusBadge status={job.status} />
          </Row>
          <Row label="Duration">{formatSeconds(jobDurationNow(job))}</Row>
          <Row label="Requested memory">{formatMb(requestedMb(job))}</Row>
          <Row label="Peak memory">
            {noBenchmark ? (
              <span className="text-muted-foreground">– no benchmark</span>
            ) : (
              formatMb(job.max_rss_mb)
            )}
          </Row>
          <Row label="CPU time">{formatSeconds(job.cpu_seconds)}</Row>
          <Row label="Threads">{job.threads ?? "–"}</Row>
          <Row label="Started">
            <DateTime value={job.started_at} />
          </Row>
          <Row label="Finished">
            <DateTime value={job.finished_at} />
          </Row>
          {job.log_path && (
            <Row label="Log">
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                render={
                  <a href={jobLogHref(run.id, job.log_path)} target="_blank" rel="noopener" />
                }
              >
                <ExternalLink className="size-3.5" />
                Open log
              </Button>
            </Row>
          )}
        </div>
        {job.status === "FAILED" && (
          <div className="flex flex-col gap-2 px-4 pt-2 text-sm">
            {job.error_message && <p className="font-mono text-xs">{job.error_message}</p>}
            {job.traceback && (
              <FoldedText trigger={`Show traceback (${tracebackLines} lines)`} text={job.traceback} />
            )}
          </div>
        )}
        {job.shellcmd && (
          <div className="px-4 pt-2">
            <FoldedText trigger="Show shell command" text={job.shellcmd} />
          </div>
        )}
      </SheetContent>
    </Sheet>
  )
}
