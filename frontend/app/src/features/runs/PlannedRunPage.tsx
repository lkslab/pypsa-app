/**
 * A study's planned run (lkslab/pypsa-app#496): the run the study is choosing,
 * before it is submitted, with its Inputs board. Once the study dispatches,
 * the board has moved to the run, and this tab points there.
 */
import { Button } from "@/components/ui/button"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { DetailSkeleton } from "@/components/skeletons"
import { TabPage } from "@/components/shell/TabPage"
import { usePlannedRun, useProjectRuns } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { closeDeletedTab, openTab, setFocusedTabState, useTabStore } from "@/stores/tabs"
import { useTabEntry } from "@/stores/tab-context"
import { PLANNED_KIND } from "./sections"

export default function PlannedRunPage() {
  const { entry } = useTabEntry()
  const sessionId = entry.desc.kind === "planned" ? entry.desc.sessionId : ""
  const projectId = useTabStore((s) => s.activeProjectId) ?? undefined
  const { runsEnabled } = useAuth()
  const planned = usePlannedRun(projectId)
  const runs = useProjectRuns(projectId, runsEnabled)

  if (planned.data && planned.data.session_id === sessionId && projectId) {
    return <TabPage kind={PLANNED_KIND} entity={{ projectId, planned: planned.data }} />
  }
  if (planned.isPending) return <DetailSkeleton />
  if (planned.error) {
    return (
      <div className="p-6">
        <ErrorState error={planned.error} onRetry={() => void planned.refetch()} className="rounded-lg border p-6" />
      </div>
    )
  }
  // Newest first: the study's latest run carries the board now.
  const run = runs.data?.data.find((r) => r.agent_session_id === sessionId)
  if (run) {
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>Submitted as a run</EmptyTitle>
          <EmptyDescription>The planned run's inputs moved to the run the study submitted.</EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button
            size="sm"
            onClick={() => {
              closeDeletedTab({ kind: "planned", sessionId })
              openTab({ kind: "run", runId: run.id })
              setFocusedTabState({ section: "inputs" })
            }}
          >
            Open run
          </Button>
        </EmptyContent>
      </Empty>
    )
  }
  return (
    <Empty className="h-full border-0">
      <EmptyHeader>
        <EmptyTitle>No planned run</EmptyTitle>
        <EmptyDescription>This study has no run in planning.</EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Button variant="outline" size="sm" onClick={() => closeDeletedTab({ kind: "planned", sessionId })}>
          Close tab
        </Button>
      </EmptyContent>
    </Empty>
  )
}
