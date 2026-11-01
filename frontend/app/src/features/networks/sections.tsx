/** The network tab's Map and Tables sections, each lazy loading its view so neither chunk loads until it is active. */
import { lazy } from "react"
import type { NetworkRef } from "./kind"

const MapView = lazy(() => import("@/features/map/MapView"))
const TablesView = lazy(() => import("@/features/tables/TablesView"))

export function MapSection({ entity }: { entity: NetworkRef }) {
  return <MapView projectId={entity.projectId} path={entity.path} />
}

export function TablesSection({ entity }: { entity: NetworkRef }) {
  return <TablesView projectId={entity.projectId} path={entity.path} />
}
