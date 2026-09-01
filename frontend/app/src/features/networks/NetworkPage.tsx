/**
 * A network on its own page, outside any project workspace. Editor only. The
 * explorer and the chat belong to a project, which this page has none of. The
 * view, the selected component and the selected row live in the query string
 * instead of the tab store.
 */
import { lazy, Suspense, useMemo } from "react"
import { Link, useParams } from "react-router"
import { Unplug } from "lucide-react"
import { IdentityBar } from "@/components/shell/IdentityBar"
import { LensToggle } from "@/components/shell/LensToggle"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useNetwork } from "@/lib/api/queries"
import { useAuth, useIsOwner } from "@/stores/auth"
import { useBreadcrumb } from "@/stores/breadcrumb"
import {
  AssignProjectMenu,
  useProjectLookup,
  reachLabel,
} from "@/features/projects/AssignProjectMenu"
import { StandaloneTabProvider, useTabField } from "@/stores/tab-context"
import { asWorkspaceView, NETWORK_LENSES, type TabDescriptor } from "@/stores/tabs"

const MapView = lazy(() => import("@/features/map/MapView"))
const TablesView = lazy(() => import("@/features/tables/TablesView"))

function NetworkEditor({ networkId }: { networkId: string }) {
  const { data: network, error } = useNetwork(networkId)
  const { deploymentMode } = useAuth()
  const isOwner = useIsOwner()
  const projects = useProjectLookup()
  const [rawView, setView] = useTabField("view", "map")
  const view = asWorkspaceView(rawView)
  const project = network?.project_id ? projects.get(network.project_id) : undefined

  // The network's name in the header crumb, nothing while it loads.
  useBreadcrumb(network ? [{ label: network.name || network.filename }] : [])

  if (error) {
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <Unplug />
          </EmptyMedia>
          <EmptyTitle>This network is unavailable</EmptyTitle>
          <EmptyDescription>
            {error instanceof Error ? error.message : String(error)}
          </EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" render={<Link to="/networks" />}>
            Back to networks
          </Button>
        </EmptyContent>
      </Empty>
    )
  }

  return (
    <div className="flex h-full flex-col bg-editor">
      <IdentityBar
        className="print:hidden"
        actions={
          <>
            {network && isOwner(network.owner.username) && (
              <AssignProjectMenu
                kind="network"
                objectId={networkId}
                projectId={network.project_id}
                effectiveVisibility={network.effective_visibility}
                showLabel={false}
              />
            )}
            <LensToggle options={NETWORK_LENSES} value={view} onChange={setView} />
          </>
        }
      >
        <span className="truncate text-[13px] font-medium">{network ? network.name || network.filename : "…"}</span>
        {/* Attached, the project decides the reach, so it is what the header
            states. Local mode has no reach to speak of. */}
        {network && project && deploymentMode !== "local" && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {reachLabel(network.effective_visibility, project.name)}
          </span>
        )}
      </IdentityBar>
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1">
          <Suspense fallback={<Spinner />}>
            {view === "tables" ? <TablesView networkId={networkId} /> : <MapView networkId={networkId} />}
          </Suspense>
        </div>
      </div>
    </div>
  )
}

export default function NetworkPage() {
  const { networkId } = useParams()
  // A fresh descriptor per render would re-render every consumer of the context.
  const desc = useMemo<TabDescriptor>(() => ({ kind: "network", networkId: networkId! }), [networkId])
  if (!networkId) return null
  return (
    <StandaloneTabProvider desc={desc}>
      <NetworkEditor networkId={networkId} />
    </StandaloneTabProvider>
  )
}
