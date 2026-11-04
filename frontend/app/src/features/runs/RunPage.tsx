import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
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
  const { data: run } = useRun(runsEnabled ? runId : undefined)

  if (mode === "loading") return <DetailSkeleton />
  if (!runsEnabled)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>Runs unavailable</EmptyTitle>
          <EmptyDescription>Runs are not enabled on this server.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  if (!run) return <DetailSkeleton />

  return <TabPage kind={KINDS.run} entity={run} />
}
