import { useEffect } from "react"
import { useNavigate } from "react-router"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { TabPage } from "@/components/shell/TabPage"
import { useAuth } from "@/stores/auth"
import { useRun } from "@/lib/api/queries"
import { DetailSkeleton } from "@/components/skeletons"
import { runPath } from "@/lib/open"
import { runIdOf, closeDeletedTab, useTabStore } from "@/stores/tabs"
import { useTabEntry } from "@/stores/tab-context"
import { RUN_KIND } from "./sections"

/** A run's tab, for watching it next to its project's other artifacts. */
export default function RunPage() {
  const navigate = useNavigate()
  const { entry } = useTabEntry()
  const runId = runIdOf(entry.desc)!
  const projectId = useTabStore((s) => s.activeProjectId)
  const { runsEnabled, mode } = useAuth()
  // Hooks run before the guards below, so the id is withheld rather than the
  // call skipped: a server with runs off has nothing to answer with.
  const { data: run, error, refetch } = useRun(runsEnabled ? runId : undefined)

  // A run addressed under the wrong project (a stale link, a moved run) settles
  // on its own project's address, the same redirect UrlSync does for a tab
  // whose artifact home is not this route's project. Reads the tab's raw
  // state rather than TabPage's resolved section, since this effect runs before
  // TabPage mounts and locks its own default.
  const rawSection = entry.state.section
  const section = typeof rawSection === "string" ? rawSection : undefined
  const rawJob = entry.state.job
  const job = typeof rawJob === "string" ? rawJob : undefined
  useEffect(() => {
    if (run && run.project_id !== projectId) {
      navigate(runPath(run.project_id, runId, { section, job }), { replace: true })
    }
  }, [run, projectId, runId, section, job, navigate])

  if (mode === "loading") return null
  if (!runsEnabled)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>Runs unavailable</EmptyTitle>
          <EmptyDescription>Runs are not enabled on this server.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  // A tab pointing at a run that is gone (deleted elsewhere, a bad link). Only
  // fires when nothing ever loaded, since a failed poll of a run already on
  // screen is not gone.
  if (error && !run) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button variant="outline" size="sm" onClick={() => closeDeletedTab({ kind: "run", runId })}>
            Close tab
          </Button>
        </div>
      </div>
    )
  }

  // Error and off-server cases handled above, so a missing run here is the
  // initial load, or a redirect to the run's own project waiting to land.
  if (!run || run.project_id !== projectId) return <DetailSkeleton />

  return <TabPage kind={RUN_KIND} entity={run} />
}
