import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { IdentityBar } from "@/components/shell/IdentityBar"
import { useNetwork } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { closeDeletedTab, networkIdOf } from "@/stores/tabs"
import { NetworkLensBody, NetworkLensToggle } from "@/features/networks/NetworkLens"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function WorkspacePage() {
  const { entry } = useTabEntry()
  const id = networkIdOf(entry.desc)
  const { data: network, error, refetch } = useNetwork(id)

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

  return (
    <div className="flex h-full min-h-0 flex-col">
      <IdentityBar actions={<NetworkLensToggle />}>
        <span className="truncate text-panel font-medium">
          {network ? network.name || network.filename : "…"}
        </span>
      </IdentityBar>
      <div className="min-h-0 flex-1">
        <NetworkLensBody networkId={id} />
      </div>
    </div>
  )
}
