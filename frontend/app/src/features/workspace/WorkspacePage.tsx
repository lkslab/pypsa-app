import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { TabPage } from "@/components/shell/TabPage"
import { useNetwork } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab, networkIdOf } from "@/stores/tabs"
import { NETWORK_KIND } from "@/features/networks"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function WorkspacePage() {
  const { entry } = useTabEntry()
  const id = networkIdOf(entry.desc)
  const { error, refetch } = useNetwork(id)

  if (!id) return null
  if (error) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => closeDeletedTab({ kind: "network", networkId: id })}
          >
            Close tab
          </Button>
        </div>
      </div>
    )
  }

  return <TabPage kind={NETWORK_KIND} entity={id} />
}
