/** The network tab's Map and Tables sections, each lazy loading its view so neither chunk loads until it is active. */
import { lazy } from "react"
import type { NetworkDescriptor } from "./kind"

const MapView = lazy(() => import("@/features/networks/map/MapView"))
const TablesView = lazy(() => import("@/features/networks/tables/TablesView"))

export function MapSection({ entity }: { entity: NetworkDescriptor }) {
  return <MapView projectId={entity.projectId} path={entity.path} />
}

export function TablesSection({ entity }: { entity: NetworkDescriptor }) {
  return <TablesView projectId={entity.projectId} path={entity.path} />
}
