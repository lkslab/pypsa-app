import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { TabPage } from "@/components/shell/TabPage"
import { useNetworkDetail } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { networkPathOf, tabKey, useTabStore } from "@/stores/tabs"
import { NETWORK_KIND } from "@/features/networks"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function WorkspacePage() {
  const { entry } = useTabEntry()
  const path = networkPathOf(entry.desc)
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

  return <TabPage kind={NETWORK_KIND} entity={{ projectId, path }} />
}
