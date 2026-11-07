import { useEffect, useState, type ReactNode } from "react"
import { ExternalLink } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { DateTime } from "@/components/date-time"
import { RunStatusBadge } from "@/components/run-status"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import type { RunJob, RunResponse } from "@/lib/api/types"
import { formatMb, formatSeconds } from "@/lib/format"
import {
  causeClassBadge,
  formatWildcards,
  jobDurationNow,
  jobLogHref,
  requestedMb,
} from "./jobs-model"

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b py-2 text-sm last:border-b-0">
      <span className="text-muted-foreground">{label}</span>
      <span className="text-right">{children}</span>
    </div>
  )
}

/** A folded block of pre-formatted text, the pattern the failure banner uses for its traceback. */
function FoldedText({ trigger, text }: { trigger: string; text: string }) {
  return (
    <Collapsible>
      <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="px-1" />}>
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
  // The Sheet stays mounted through a close so its exit animation plays:
  // `job` goes undefined the instant a close is requested (or a poll drops it
  // from the payload), so we render the last-known job while `open` drives
  // the visibility the Sheet animates on.
  const [lastJob, setLastJob] = useState(job)
  useEffect(() => {
    if (job) setLastJob(job)
  }, [job])
  const shown = job ?? lastJob

  if (!shown) return null

  const wildcards = formatWildcards(shown.wildcards)
  const tracebackLines = shown.traceback ? shown.traceback.split("\n").length : 0
  const causeBadge = causeClassBadge(shown.cause_class)
  const noBenchmark = shown.max_rss_mb === null || shown.max_rss_mb === undefined

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <SheetContent className="gap-0">
        <SheetHeader className="border-b">
          <SheetTitle className="font-mono">{shown.rule}</SheetTitle>
          {wildcards && <SheetDescription>{wildcards}</SheetDescription>}
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-6 pt-2 pb-6">
          <div className="flex flex-col">
            <Row label="Status">
              <RunStatusBadge status={shown.status} />
            </Row>
            {causeBadge && (
              <Row label="Cause">
                <Badge variant={causeBadge.variant}>{causeBadge.label}</Badge>
              </Row>
            )}
            {shown.scheduler_job_id && (
              <Row label="Scheduler job">
                <span className="font-mono text-xs">{shown.scheduler_job_id}</span>
              </Row>
            )}
            <Row label="Cache">
              {shown.cache === "HIT"
                ? "hit"
                : shown.cache === "STORED"
                  ? "stored"
                  : shown.status === "COMPLETED"
                    ? "not cacheable"
                    : "–"}
            </Row>
            <Row label="Reason">{shown.reason ?? "–"}</Row>
            <Row label="Duration">{formatSeconds(jobDurationNow(shown))}</Row>
            <Row label="Requested memory">{formatMb(requestedMb(shown))}</Row>
            <Row label="Peak memory">
              {noBenchmark ? (
                <span className="text-muted-foreground">– no benchmark</span>
              ) : (
                formatMb(shown.max_rss_mb)
              )}
            </Row>
            <Row label="CPU time">{formatSeconds(shown.cpu_seconds)}</Row>
            <Row label="Threads">{shown.threads ?? "–"}</Row>
            <Row label="Started">
              <DateTime value={shown.started_at} />
            </Row>
            <Row label="Finished">
              <DateTime value={shown.finished_at} />
            </Row>
          </div>
          {shown.status === "FAILED" && (
            <div className="flex flex-col gap-2 text-sm">
              <span className="text-xs font-medium text-muted-foreground">Error</span>
              {shown.error_message && (
                <p className="rounded-md bg-destructive/5 px-3 py-2 font-mono text-xs text-destructive">
                  {shown.error_message}
                </p>
              )}
              {shown.traceback && (
                <FoldedText
                  trigger={`Show traceback (${tracebackLines} lines)`}
                  text={shown.traceback}
                />
              )}
            </div>
          )}
          {shown.shellcmd && <FoldedText trigger="Show shell command" text={shown.shellcmd} />}
        </div>
        {shown.log_path && (
          <SheetFooter className="flex-row justify-end border-t px-6 py-4">
            <Button
              variant="outline"
              render={
                <a href={jobLogHref(run.id, shown.log_path)} target="_blank" rel="noopener" />
              }
            >
              <ExternalLink data-icon="inline-start" />
              Open log
            </Button>
          </SheetFooter>
        )}
      </SheetContent>
    </Sheet>
  )
}
