import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { ErrorState } from "@/components/list-rows"
import { useAuth } from "@/stores/auth"
import { useRun } from "@/lib/api/queries"
import { DetailSkeleton } from "@/components/skeletons"
import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** A run's tab, for watching it next to its project's other artifacts. */
export default function RunPage() {
  const runId = useDescriptor("run").runId
  const { runsEnabled, mode } = useAuth()
  // Hooks run before the guards below, so the id is withheld rather than the
  // call skipped: a server with runs off has nothing to answer with.
  const { data: run, error, refetch } = useRun(runsEnabled ? runId : undefined)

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
      </div>
    )
  }

  if (!run) return <DetailSkeleton />

  return <TabPage kind={KINDS.run} entity={run} />
}
