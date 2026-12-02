import { useMemo } from "react"
import { ArrowRight, X } from "lucide-react"
import { RunStatusBadge } from "@/components/run-status"
import { Button } from "@/components/ui/button"
import type { RunJob } from "@/lib/api/types"
import { formatMb, formatSeconds } from "@/lib/format"
import { DataCard } from "./DataCard"
import { useDataFiles, type DataFile } from "./data-card-model"
import { formatWildcards, isCached, jobDuration } from "./timeline-model"

export const PEEK_HEIGHT_PX = 256

function Cards({
  title,
  files,
  runId,
  projectId,
}: {
  title: string
  files: DataFile[]
  runId: string
  projectId: string
}) {
  return (
    <section className="flex min-w-0 flex-col gap-1.5" aria-label={title}>
      <h3 className="text-2xs font-medium text-muted-foreground">{title}</h3>
      {files.length === 0 ? (
        <p className="text-xs text-muted-foreground">None</p>
      ) : (
        <div className="flex gap-2">
          {files.map((file) => (
            <div key={file.path} className="w-40 shrink-0">
              <DataCard file={file} runId={runId} projectId={projectId} />
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

/** The expansion under a picked bar's row: head line, then Inputs, an arrow, Outputs. */
export function JobPeek({
  job,
  jobs,
  runId,
  projectId,
  live,
  now,
  onDetails,
  onClose,
}: {
  job: RunJob
  jobs: RunJob[]
  runId: string
  projectId: string
  live: boolean
  now: number
  onDetails(): void
  onClose(): void
}) {
  const inputs = useMemo(() => job.inputs ?? [], [job])
  const outputs = useMemo(() => job.outputs ?? [], [job])
  const paths = useMemo(() => [...inputs, ...outputs], [inputs, outputs])
  const files = useDataFiles(projectId, paths, { jobs, live })

  const wildcards = formatWildcards(job.wildcards)
  const wall = jobDuration(job, now)
  const facts = [
    { key: "wall", text: wall !== null && formatSeconds(wall) },
    {
      key: "threads",
      text: job.threads != null && `${job.threads} ${job.threads === 1 ? "thread" : "threads"}`,
    },
    { key: "memory", text: job.max_rss_mb != null && formatMb(job.max_rss_mb) },
  ]

  return (
    <div data-testid="job-peek" className="flex h-64 flex-col overflow-hidden border-y bg-muted/20">
      <div className="flex shrink-0 items-center gap-2 px-3 py-1.5 text-xs">
        <RunStatusBadge status={job.status} />
        <span className="font-mono font-medium">{job.rule}</span>
        {wildcards && <span className="font-mono text-muted-foreground">{wildcards}</span>}
        {facts.map(
          (fact) =>
            fact.text && (
              <span key={fact.key} className="tabular-nums">
                {fact.text}
              </span>
            ),
        )}
        {isCached(job) && <span className="text-muted-foreground">cached</span>}
        <span className="ml-auto flex items-center gap-1">
          <Button variant="outline" size="xs" className="max-md:min-h-11" onClick={onDetails}>
            Details
          </Button>
          <Button
            variant="ghost"
            size="icon-xs"
            className="max-md:size-11"
            aria-label="Close job"
            onClick={onClose}
          >
            <X />
          </Button>
        </span>
      </div>
      {job.status === "FAILED" && job.error_message && (
        <p className="line-clamp-3 shrink-0 px-3 pb-1.5 font-mono text-xs text-destructive">
          {job.error_message}
        </p>
      )}
      <div className="flex min-h-0 flex-1 items-start gap-3 overflow-auto px-3 pb-3">
        <Cards
          title="Inputs"
          files={files.slice(0, inputs.length)}
          runId={runId}
          projectId={projectId}
        />
        <ArrowRight className="mt-16 size-4 shrink-0 text-muted-foreground" aria-hidden />
        <Cards
          title="Outputs"
          files={files.slice(inputs.length)}
          runId={runId}
          projectId={projectId}
        />
      </div>
    </div>
  )
}
