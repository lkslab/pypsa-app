import { useEffect } from "react"
import { useNavigate } from "react-router"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { useAuth } from "@/stores/auth"
import { useRun } from "@/lib/api/queries"
import { DetailSkeleton } from "@/components/skeletons"
import { KINDS, TabPage, tabHref, closeDeletedTab, useDescriptor, useTabEntry, useTabStore } from "@/workspace"

/** A run's tab, for watching it next to its project's other artifacts. */
export default function RunPage() {
  const navigate = useNavigate()
  const { entry } = useTabEntry()
  const runId = useDescriptor("run").runId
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
  useEffect(() => {
    if (run && run.project_id !== projectId) {
      navigate(tabHref(run.project_id, entry.desc, entry.state.fields), { replace: true })
    }
  }, [run, projectId, entry.desc, entry.state.fields, navigate])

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

  return <TabPage kind={KINDS.run} entity={run} />
}
