/**
 * The Map/Tables lens for a network tab, shared by the workspace tab and the
 * standalone network page. The toggle and the body each read the "view" tab
 * field independently, so either can sit anywhere in the surface (the toggle
 * in the identity bar's actions, the body filling the rest).
 */
import { lazy, Suspense } from "react"
import { Map, Table } from "lucide-react"
import { LensToggle, type LensOption } from "@/components/shell/LensToggle"
import { Spinner } from "@/components/ui/spinner"
import { useTabField } from "@/stores/tab-context"

export type NetworkView = "map" | "tables"

export const NETWORK_LENSES: LensOption<NetworkView>[] = [
  { id: "map", label: "Map", icon: Map },
  { id: "tables", label: "Tables", icon: Table },
]

const TablesView = lazy(() => import("@/features/tables/TablesView"))
const MapView = lazy(() => import("@/features/map/MapView"))

/** Any value that is not "tables" reads as the map lens, including one from a stale link. */
const asView = (raw: string): NetworkView => (raw === "tables" ? "tables" : "map")

export function NetworkLensToggle() {
  const [rawView, setView] = useTabField("view", "map")
  return <LensToggle options={NETWORK_LENSES} value={asView(rawView)} onChange={setView} />
}

export function NetworkLensBody({ networkId }: { networkId: string }) {
  const [rawView] = useTabField("view", "map")
  return (
    <Suspense fallback={<Spinner />}>
      {asView(rawView) === "tables" ? (
        <TablesView networkId={networkId} />
      ) : (
        <MapView networkId={networkId} />
      )}
    </Suspense>
  )
}
