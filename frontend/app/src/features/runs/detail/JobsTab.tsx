import { useEffect, useMemo } from "react"
import { ListChecks, Search } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { DetailSkeleton } from "@/components/skeletons"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Toolbar } from "@/components/shell/Toolbar"
import { isTerminalRun, useRunJobs } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/client"
import { useSectionState } from "@/stores/tab-context"
import { cn } from "@/lib/utils"
import { buildJobsView, filterLanes } from "./jobs-model"
import { JobDrawer } from "./JobDrawer"
import { JobTimeline } from "./JobTimeline"

function LegendSwatch({ swatchClassName, label }: { swatchClassName: string; label: string }) {
  return (
    <span className="flex items-center gap-1.5 whitespace-nowrap">
      <span className={cn("size-2 rounded-full", swatchClassName)} />
      {label}
    </span>
  )
}

/**
 * The Jobs section: a filterable rule-by-rule timeline plus a drawer for one
 * job's detail. Polls at the run's own cadence while live, so the timeline
 * grows as the run reports more jobs; `now` is the last poll's fetch time
 * rather than the wall clock, so it only moves when new data lands and the
 * view memo actually holds between renders.
 */
export function JobsTab({
  run,
  selectedJob,
  onSelectJob,
}: {
  run: RunResponse
  selectedJob: string
  onSelectJob: (id: string) => void
}) {
  const terminal = isTerminalRun(run.status)
  const { data, isPending, dataUpdatedAt } = useRunJobs(run.id, !terminal)
  const [{ query, dimCached }, setJobsState] = useSectionState("jobs", { query: "", dimCached: false })
  const setQuery = (v: string) => setJobsState({ query: v })
  const setDimCached = (v: boolean) => setJobsState({ dimCached: v })
  // The timestamp of the last successful fetch, not the wall clock: it only
  // moves when a poll lands, so the memos below hold between polls instead of
  // recomputing on every render (a keystroke in the filter box included).
  const now = dataUpdatedAt

  const view = useMemo(() => (data ? buildJobsView(data, now) : null), [data, now])
  const lanes = useMemo(() => (view ? filterLanes(view.lanes, query) : []), [view, query])

  const selectedRow = data?.jobs.find((job) => String(job.snakemake_job_id) === selectedJob)

  // A deep link or a stale drawer pointing at a job that fell out of the
  // payload (or never existed) closes rather than sitting open on nothing.
  useEffect(() => {
    if (!data || selectedJob === "") return
    if (!data.jobs.some((job) => String(job.snakemake_job_id) === selectedJob)) onSelectJob("")
  }, [data, selectedJob, onSelectJob])

  if (isPending) return <DetailSkeleton />

  if (data && data.jobs.length === 0 && terminal) {
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <ListChecks />
          </EmptyMedia>
          <EmptyTitle>No job records for this run</EmptyTitle>
          <EmptyDescription>
            The workflow reported no per-job events (Snakemake 8 or a run that never started)
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    )
  }

  if (!data || !view) return null

  const totalFailed = data.rules.reduce((sum, rule) => sum + rule.failed, 0)
  const totalCached = data.rules.reduce((sum, rule) => sum + rule.cached, 0)

  return (
    <div className="flex h-full flex-col">
      <Toolbar
        end={
          <>
            <LegendSwatch swatchClassName="bg-primary" label="Completed" />
            <LegendSwatch swatchClassName="bg-destructive" label="Failed" />
            {!terminal && <LegendSwatch swatchClassName="bg-info" label="Running" />}
            <LegendSwatch swatchClassName="border border-primary bg-transparent" label="Cached" />
          </>
        }
      >
        <div className="relative w-56">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter rules"
            aria-label="Filter rules"
            className="h-8 pl-8 text-sm"
          />
        </div>
        <div className="flex items-center gap-1">
          <Badge variant="secondary">{data.jobs.length} jobs</Badge>
          {totalFailed > 0 && <Badge variant="destructive">{totalFailed} failed</Badge>}
          {totalCached > 0 && <Badge variant="outline">{totalCached} cached</Badge>}
        </div>
        {totalCached > 0 && (
          <label className="flex items-center gap-1.5">
            Dim cached
            <Switch checked={dimCached} onCheckedChange={setDimCached} />
          </label>
        )}
      </Toolbar>
      <div className="min-h-0 flex-1 overflow-auto">
        <JobTimeline
          view={view}
          lanes={lanes}
          now={now}
          dimCached={dimCached}
          onSelectJob={(id) => onSelectJob(String(id))}
        />
      </div>
      <JobDrawer
        run={run}
        job={selectedRow}
        open={selectedJob !== "" && !!selectedRow}
        onClose={() => onSelectJob("")}
      />
    </div>
  )
}
