/**
 * The run tab's kind descriptor, seven sections, each a thin adapter from the
 * tab's entity (the run RunPage fetches and keeps polling while live) and the
 * tab's own state onto a section body's props; and the planned run's, whose
 * one section is its Inputs board (lkslab/pypsa-app#496).
 */
import { lazy, Suspense, useMemo } from "react"
import { Spinner } from "@/components/ui/spinner"
import type { TabKindDescriptor } from "@/components/shell/tab-kind"
import type { PlannedRun, RunResponse } from "@/lib/api/client"
import { isTerminalRun, useProject } from "@/lib/api/queries"
import { PLANNED_STAGE_LABEL, runLabel } from "@/lib/run-label"
import { useTabEntry, useTabField } from "@/stores/tab-context"
import { ConfigTab } from "./detail/ConfigTab"
import { ExecutionTab } from "./detail/ExecutionTab"
import { JobsTab } from "./detail/JobsTab"
import { OutputsTab } from "./detail/OutputsTab"
import { OverviewTab } from "./detail/OverviewTab"
import { EXECUTION_REST, type ExecutionState } from "./detail/timeline-model"

const BoardView = lazy(() => import("@/features/boards").then((m) => ({ default: m.BoardView })))

function OverviewSection({ entity: run }: { entity: RunResponse }) {
  // For the role line, which names the project the role comes from.
  const { data: project } = useProject(run.project_id)
  const { setState } = useTabEntry()
  return (
    <OverviewTab
      run={run}
      projectName={project?.name}
      onOpenSection={() => {
        // "View logs" on a failed run opens on the failed job's own log.
        const failed = run.failed_job?.snakemake_job_id
        const logs: ExecutionState =
          failed === undefined ? EXECUTION_REST : { picked: failed, log: { job: failed } }
        setState({ section: "logs", "section:logs": logs })
      }}
      onShowJob={(snakemakeJobId) => setState({ section: "jobs", job: String(snakemakeJobId) })}
    />
  )
}

/** The run's Inputs board: the maps of what it starts from. */
function InputsSection({ entity: run }: { entity: RunResponse }) {
  const scope = useMemo(() => ({ kind: "run" as const, id: run.id }), [run.id])
  return (
    <Suspense fallback={<Spinner />}>
      <BoardView
        projectId={run.project_id}
        scope={scope}
        name={runLabel(run.configfile, run.workflow)}
        subject="this run"
        emptyTitle="No inputs to show"
      />
    </Suspense>
  )
}

/** The run's Results board: its scenarios side by side, one statistic each (scope kind `compare`). */
function ResultsSection({ entity: run }: { entity: RunResponse }) {
  const scope = useMemo(() => ({ kind: "compare" as const, id: run.id }), [run.id])
  return (
    <Suspense fallback={<Spinner />}>
      <BoardView
        projectId={run.project_id}
        scope={scope}
        name={`${runLabel(run.configfile, run.workflow)}, its scenarios`}
        subject="this run's scenarios"
        emptyTitle="Nothing to compare"
      />
    </Suspense>
  )
}

function JobsSection({ entity: run }: { entity: RunResponse }) {
  // The job a viewer asked to see, e.g. from the failure banner's "Show job".
  const [selectedJob, setSelectedJob] = useTabField("job", "")
  return <JobsTab run={run} selectedJob={selectedJob} onSelectJob={setSelectedJob} />
}

function LogsSection({ entity: run }: { entity: RunResponse }) {
  return <ExecutionTab run={run} />
}

function OutputsSection({ entity: run }: { entity: RunResponse }) {
  return (
    <OutputsTab
      projectId={run.project_id}
      runId={run.id}
      live={!isTerminalRun(run.status)}
    />
  )
}

function ConfigSection({ entity: run }: { entity: RunResponse }) {
  return <ConfigTab runId={run.id} projectId={run.project_id} />
}

/** The run tab's entity is the run itself. */
export const RUN_KIND: TabKindDescriptor<RunResponse> = {
  sections: [
    { id: "overview", label: "Overview", component: OverviewSection },
    { id: "inputs", label: "Inputs", component: InputsSection },
    { id: "results", label: "Results", component: ResultsSection },
    { id: "jobs", label: "Jobs", component: JobsSection },
    { id: "logs", label: "Logs", component: LogsSection },
    { id: "outputs", label: "Outputs", component: OutputsSection },
    { id: "config", label: "Config", component: ConfigSection },
  ],
  defaultSection: (run) => (isTerminalRun(run.status) ? "overview" : "logs"),
}

/** The planned run's tab entity: its project and the run the study plans. */
export interface PlannedRef {
  projectId: string
  planned: PlannedRun
}

function PlannedInputsSection({ entity }: { entity: PlannedRef }) {
  const { projectId, planned } = entity
  const scope = useMemo(() => ({ kind: "planned" as const, id: planned.session_id }), [planned.session_id])
  const countries = planned.countries?.length ? planned.countries.join(", ") : "the default countries"
  return (
    <Suspense fallback={<Spinner />}>
      <BoardView
        projectId={projectId}
        scope={scope}
        name="the planned run"
        subject="this study"
        emptyTitle="No inputs to show"
        header={
          <p className="text-xs text-muted-foreground">
            {PLANNED_STAGE_LABEL[planned.stage]} · maps framed on {countries}
          </p>
        }
      />
    </Suspense>
  )
}

/** The planned run's one section: its Inputs board, so it shows no section bar. */
export const PLANNED_KIND: TabKindDescriptor<PlannedRef> = {
  sections: [{ id: "inputs", label: "Inputs", component: PlannedInputsSection }],
  defaultSection: () => "inputs",
}
