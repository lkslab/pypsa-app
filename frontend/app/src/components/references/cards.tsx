import type { ReactNode } from "react"
import { FileText } from "lucide-react"
import { isTerminalRun, useRun } from "@/lib/api/queries"
import type { NetworkResponse, ReportResponse, RunResponse } from "@/lib/api/client"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunProgress, RunStatusDot } from "@/components/run-status"
import { formatBytes, formatDate, formatDuration, formatRelative } from "@/lib/format"
import { runLabel } from "@/lib/run-label"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { useTick } from "@/lib/use-tick"

/** One key/value line in a hover card's detail grid, a fixed-width label and a flexible value. */
function KvRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex gap-2 text-xs">
      <span className="w-22 shrink-0 text-muted-foreground">{label}</span>
      <span className="min-w-0 flex-1 tabular-nums">{children}</span>
    </div>
  )
}

function CardTitle({ icon, label }: { icon: ReactNode; label: string }) {
  return (
    <div className="flex items-center gap-1.5 font-medium">
      <span className="shrink-0">{icon}</span>
      <span className="truncate">{label}</span>
    </div>
  )
}

export function RunCard({ entity: run }: { entity: RunResponse }) {
  const running = run.status === "RUNNING"
  const terminal = isTerminalRun(run.status)
  useTick(running)

  const subtitle = running
    ? `Run · Running${run.started_at ? ` · ${formatDuration(run.started_at)}` : ""}`
    : `Run · ${RUN_STATUS_LABEL[run.status]}${run.exit_code != null ? ` · exit ${run.exit_code}` : ""}`

  return (
    <>
      <CardTitle
        icon={<RunStatusDot status={run.status} className="size-3.5" />}
        label={run.configfile ?? runLabel(undefined, run.workflow)}
      />
      <div className="text-xs text-muted-foreground">{subtitle}</div>
      {running && run.total_job_count ? (
        <RunProgress finished={run.jobs_finished} total={run.total_job_count} />
      ) : null}
      <div className="flex flex-col gap-1">
        {terminal && run.started_at && (
          <KvRow label="Duration">{formatDuration(run.started_at, run.completed_at)}</KvRow>
        )}
        <KvRow label="Jobs">{`${run.jobs_finished ?? 0} / ${run.total_job_count ?? "–"}`}</KvRow>
        {run.started_at && <KvRow label="Started">{formatDate(run.started_at)}</KvRow>}
        {run.git_ref && run.git_sha && (
          <KvRow label="Commit">
            {`${run.git_ref} @ ${run.git_sha.slice(0, 7)}${run.git_dirty ? " (dirty)" : ""}`}
          </KvRow>
        )}
        <KvRow label="Networks">{`${run.networks.length} imported`}</KvRow>
      </div>
    </>
  )
}

export function NetworkCard({ entity: network }: { entity: NetworkResponse }) {
  const sourceRun = useRun(network.source_run_id ?? undefined)
  const snapshots = network.dimensions?.timesteps.count
  const buses = network.components_count?.Bus
  const totalComponents = network.components_count
    ? Object.values(network.components_count).reduce((sum, n) => sum + n, 0)
    : undefined

  return (
    <>
      <CardTitle icon={<PypsaIcon className="size-3.5" />} label={network.name || network.filename} />
      <div className="text-xs text-muted-foreground">{`Network · ${formatBytes(network.record_size)}`}</div>
      <div className="flex flex-col gap-1">
        {snapshots != null && <KvRow label="Snapshots">{snapshots}</KvRow>}
        {buses != null && <KvRow label="Buses">{buses}</KvRow>}
        {totalComponents != null && <KvRow label="Components">{totalComponents}</KvRow>}
        {network.source_run_id && (
          <KvRow label="From run">
            {sourceRun.isPending
              ? "…"
              : sourceRun.data
                ? (sourceRun.data.configfile ?? runLabel(undefined, sourceRun.data.workflow))
                : "not found"}
          </KvRow>
        )}
      </div>
    </>
  )
}

/** A qualifying markdown line is non-empty and not a heading or a directive. */
function excerptLine(lines: string[]): string | undefined {
  return lines.find((line) => line.length > 0 && !line.startsWith("#") && !line.startsWith("::"))
}

export function ReportCard({ entity: report }: { entity: ReportResponse }) {
  const lines = report.markdown.split("\n").map((line) => line.trim())
  const sections = lines.filter((line) => line.startsWith("## ")).length
  const figures = lines.filter((line) => line.startsWith("::plot") || line.startsWith("::figure")).length
  const excerpt = excerptLine(lines)

  return (
    <>
      <CardTitle icon={<FileText className="size-3.5" />} label={report.name} />
      <div className="text-xs text-muted-foreground">{`Report · updated ${formatRelative(report.updated_at)}`}</div>
      {excerpt && <p className="line-clamp-3 text-xs">{excerpt}</p>}
      <div className="text-xs text-muted-foreground">{`${sections} sections · ${figures} figures`}</div>
    </>
  )
}

/** Hover-card body for a reference id that resolved to nothing this viewer can reach. */
export function NotFoundCard({ noun, id }: { noun: string; id: string }) {
  return (
    <>
      <div className="font-medium">{`${noun} not found`}</div>
      <p className="text-xs text-muted-foreground">
        {`It was deleted, or it belongs to a project you cannot open. Id ${id.slice(0, 8)}.`}
      </p>
    </>
  )
}
