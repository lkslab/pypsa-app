/**
 * The run tab's five sections, each a thin adapter from the
 * tab's entity (the run RunPage fetches and keeps polling while live) and the
 * tab's own state onto a section body's props.
 */
import type { RunResponse } from "@/lib/api/client"
import { isTerminalRun, useProject } from "@/lib/api/queries"
import { useTabEntry, useTabField } from "@/workspace"
import { ConfigTab } from "./detail/ConfigTab"
import { JobsTab } from "./detail/JobsTab"
import { LogViewer } from "./detail/LogViewer"
import { OutputsTab } from "./detail/OutputsTab"
import { OverviewTab } from "./detail/OverviewTab"

export function OverviewSection({ entity: run }: { entity: RunResponse }) {
  // For the role line, which names the project the role comes from.
  const { data: project } = useProject(run.project_id)
  const { setFields } = useTabEntry()
  return (
    <OverviewTab
      run={run}
      projectName={project?.name}
      onOpenSection={() => setFields({ section: "logs" })}
      onShowJob={(snakemakeJobId) => setFields({ section: "jobs", job: String(snakemakeJobId) })}
    />
  )
}

export function JobsSection({ entity: run }: { entity: RunResponse }) {
  // The job a viewer asked to see, e.g. from the failure banner's "Show job".
  const [selectedJob, setSelectedJob] = useTabField("job")
  return <JobsTab run={run} selectedJob={selectedJob} onSelectJob={setSelectedJob} />
}

export function LogsSection({ entity: run }: { entity: RunResponse }) {
  return <LogViewer runId={run.id} cancelling={run.cancelling && !isTerminalRun(run.status)} />
}

export function OutputsSection({ entity: run }: { entity: RunResponse }) {
  return (
    <OutputsTab
      projectId={run.project_id}
      runId={run.id}
      live={!isTerminalRun(run.status)}
    />
  )
}

export function ConfigSection({ entity: run }: { entity: RunResponse }) {
  return <ConfigTab runId={run.id} projectId={run.project_id} />
}
