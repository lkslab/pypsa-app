import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { useNetworkDetail } from "@/lib/api/queries"
import { KINDS, TabPage, tabKey, useDescriptor, useTabStore } from "@/workspace"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function NetworkTab() {
  const { path } = useDescriptor("network")
  const projectId = useTabStore((s) => s.activeProjectId) ?? undefined
  const { error, refetch } = useNetworkDetail(projectId, path)

  if (!path || !projectId) return null
  if (error) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => useTabStore.getState().closeTabInProject(projectId, tabKey({ kind: "network", path }))}
          >
            Close tab
          </Button>
        </div>
      </div>
    )
  }

  return <TabPage kind={KINDS.network} entity={{ projectId, path }} />
}
