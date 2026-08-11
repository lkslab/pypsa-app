import { lazy, Suspense } from "react"
import { Unplug } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { useNetwork } from "@/lib/api/queries"
import { useTabEntry, useTabField } from "@/stores/tab-context"
import { closeDeletedTab, networkIdOf, type WorkspaceView } from "@/stores/tabs"

const MapView = lazy(() => import("@/features/map/MapView"))
const TablesView = lazy(() => import("@/features/tables/TablesView"))

/**
 * A tab pointing at a network that is gone (deleted elsewhere, stale deep link).
 * Without this the views sit on their loading spinner forever.
 */
function NetworkUnavailable({ networkId, message }: { networkId: string; message: string }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <Unplug className="size-8 text-muted-foreground" />
      <div>
        <p className="font-medium">This network is unavailable</p>
        <p className="max-w-md text-sm text-muted-foreground">{message}</p>
      </div>
      <Button variant="outline" onClick={() => closeDeletedTab({ kind: "network", networkId })}>
        Close tab
      </Button>
    </div>
  )
}

/** The editor for a network. Workbench chrome (tabs, panels, breadcrumbs) lives in the editor group. */
export default function WorkspacePage() {
  const { entry } = useTabEntry()
  const id = networkIdOf(entry.desc)
  const [rawView] = useTabField("view", "map")
  // A stale "report" from before reports became tabs of their own lands on the map.
  const view: WorkspaceView = rawView === "tables" ? rawView : "map"
  const { error } = useNetwork(id)

  if (!id) return null
  if (error) {
    return <NetworkUnavailable networkId={id} message={error instanceof Error ? error.message : String(error)} />
  }

  return (
    <Suspense fallback={<Spinner />}>
      {view === "tables" ? <TablesView networkId={id} /> : <MapView networkId={id} />}
    </Suspense>
  )
}
