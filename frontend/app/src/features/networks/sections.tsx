/**
 * The network tab's kind descriptor, a Map and a Tables section, each lazy
 * loading its view so neither chunk loads until its section is active.
 */
import { lazy, Suspense } from "react"
import { Spinner } from "@/components/ui/spinner"
import type { TabKindDescriptor } from "@/components/shell/tab-kind"

const MapView = lazy(() => import("@/features/map/MapView"))
const TablesView = lazy(() => import("@/features/tables/TablesView"))

function MapSection({ entity }: { entity: string }) {
  return (
    <Suspense fallback={<Spinner />}>
      <MapView networkId={entity} />
    </Suspense>
  )
}

function TablesSection({ entity }: { entity: string }) {
  return (
    <Suspense fallback={<Spinner />}>
      <TablesView networkId={entity} />
    </Suspense>
  )
}

/** The network tab's entity is the network id. */
export const NETWORK_KIND: TabKindDescriptor<string> = {
  sections: [
    { id: "map", label: "Map", component: MapSection },
    { id: "tables", label: "Tables", component: TablesSection },
  ],
  defaultSection: () => "map",
}
