/**
 * The run tab's kind descriptor, five sections, each a thin adapter from the
 * tab's entity (the run RunPage fetches and keeps polling while live) and the
 * tab's own state onto a section body's props.
 */
import type { TabKindDescriptor } from "@/components/shell/tab-kind"
import type { RunResponse } from "@/lib/api/client"
import { isTerminalRun, useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { useTabEntry, useTabField } from "@/stores/tab-context"
import { ConfigTab } from "./detail/ConfigTab"
import { JobsTab } from "./detail/JobsTab"
import { LogViewer } from "./detail/LogViewer"
import { OutputsTab } from "./detail/OutputsTab"
import { OverviewTab } from "./detail/OverviewTab"

function OverviewSection({ entity: run }: { entity: RunResponse }) {
  // For the role line, which names the project the role comes from.
  const { data: project } = useProject(run.project_id)
  const { setState } = useTabEntry()
  return (
    <OverviewTab
      run={run}
      projectName={project?.name}
      onOpenSection={() => setState({ section: "logs" })}
      onShowJob={(snakemakeJobId) => setState({ section: "jobs", job: String(snakemakeJobId) })}
    />
  )
}

function JobsSection({ entity: run }: { entity: RunResponse }) {
  // The job a viewer asked to see, e.g. from the failure banner's "Show job".
  const [selectedJob, setSelectedJob] = useTabField("job", "")
  return <JobsTab run={run} selectedJob={selectedJob} onSelectJob={setSelectedJob} />
}

function LogsSection({ entity: run }: { entity: RunResponse }) {
  return <LogViewer runId={run.id} />
}

function OutputsSection({ entity: run }: { entity: RunResponse }) {
  return (
    <OutputsTab
      projectId={run.project_id}
      runId={run.id}
      networks={run.networks}
      live={!isTerminalRun(run.status)}
      canPromote={canEdit(run.effective_role)}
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
    { id: "jobs", label: "Jobs", component: JobsSection },
    { id: "logs", label: "Logs", component: LogsSection },
    { id: "outputs", label: "Outputs", component: OutputsSection },
    { id: "config", label: "Config", component: ConfigSection },
  ],
  defaultSection: (run) => (isTerminalRun(run.status) ? "overview" : "logs"),
}
