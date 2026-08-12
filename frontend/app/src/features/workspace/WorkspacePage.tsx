import { lazy, Suspense } from "react"
import { Spinner } from "@/components/ui/spinner"
import { UnavailableTab } from "@/components/UnavailableTab"
import { useNetwork } from "@/lib/api/queries"
import { useTabEntry, useTabField } from "@/stores/tab-context"
import { networkIdOf, type WorkspaceView } from "@/stores/tabs"

const MapView = lazy(() => import("@/features/map/MapView"))
const TablesView = lazy(() => import("@/features/tables/TablesView"))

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
    return (
      <UnavailableTab
        title="This network is unavailable"
        message={error instanceof Error ? error.message : String(error)}
        desc={{ kind: "network", networkId: id }}
      />
    )
  }

  return (
    <Suspense fallback={<Spinner />}>
      {view === "tables" ? <TablesView networkId={id} /> : <MapView networkId={id} />}
    </Suspense>
  )
}
