/**
 * The network tab's kind descriptor: a Map, a Tables and a Results section,
 * each lazy loading its view so no chunk loads until its section is active.
 */
import { lazy, Suspense } from "react"
import { Spinner } from "@/components/ui/spinner"
import type { TabKindDescriptor } from "@/components/shell/tab-kind"

const MapView = lazy(() => import("@/features/map/MapView"))
const TablesView = lazy(() => import("@/features/tables/TablesView"))
const ResultsView = lazy(() => import("@/features/networks/results/ResultsView"))

/** The network tab's entity: the project and the record path inside it. */
export interface NetworkRef {
  projectId: string
  path: string
}

function MapSection({ entity }: { entity: NetworkRef }) {
  return (
    <Suspense fallback={<Spinner />}>
      <MapView projectId={entity.projectId} path={entity.path} />
    </Suspense>
  )
}

function TablesSection({ entity }: { entity: NetworkRef }) {
  return (
    <Suspense fallback={<Spinner />}>
      <TablesView projectId={entity.projectId} path={entity.path} />
    </Suspense>
  )
}

function ResultsSection({ entity }: { entity: NetworkRef }) {
  return (
    <Suspense fallback={<Spinner />}>
      <ResultsView projectId={entity.projectId} path={entity.path} />
    </Suspense>
  )
}

export const NETWORK_KIND: TabKindDescriptor<NetworkRef> = {
  sections: [
    { id: "map", label: "Map", component: MapSection },
    { id: "tables", label: "Tables", component: TablesSection },
    { id: "results", label: "Results", component: ResultsSection },
  ],
  defaultSection: () => "map",
}
