/**
 * A network on its own page, outside any project workspace. Editor only. The
 * explorer and the chat belong to a project, which this page has none of. The
 * selected component and the selected row live in the query string instead of
 * the tab store.
 */
import { useMemo } from "react"
import { Link, useParams } from "react-router"
import { Download } from "lucide-react"
import { IdentityBar } from "@/components/shell/IdentityBar"
import { Button } from "@/components/ui/button"
import { ErrorState } from "@/components/list-rows"
import { useDocumentTitle } from "@/lib/document-title"
import { useNetwork } from "@/lib/api/queries"
import { useAuth, useIsOwner } from "@/stores/auth"
import { useBreadcrumb } from "@/stores/breadcrumb"
import { AssignProjectMenu } from "@/features/projects/AssignProjectMenu"
import { useProjectLookup, reachLabel } from "@/features/projects/data"
import { NetworkLensBody, NetworkLensToggle } from "@/features/networks/NetworkLens"
import { StandaloneTabProvider } from "@/stores/tab-context"
import type { TabDescriptor } from "@/stores/tabs"

function NetworkEditor({ networkId }: { networkId: string }) {
  const { data: network, error, refetch } = useNetwork(networkId)
  const { deploymentMode } = useAuth()
  const isOwner = useIsOwner()
  const projects = useProjectLookup()
  const project = network?.project_id ? projects.get(network.project_id) : undefined

  // The network's name in the header crumb and the tab title, nothing while it loads.
  const name = network ? network.name || network.filename : undefined
  useBreadcrumb(name ? [{ label: name }] : [])
  useDocumentTitle(name)

  if (error) {
    return (
      <div className="flex h-full flex-col gap-3 p-6">
        <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
        <div>
          <Button variant="outline" size="sm" render={<Link to="/networks" />}>
            Back to networks
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col bg-editor">
      <IdentityBar
        className="print:hidden"
        actions={
          <>
            <NetworkLensToggle />
            {network && (
              <Button
                variant="ghost"
                size="sm"
                aria-label="Download .nc"
                render={<a href={`/api/v1/networks/${networkId}/export`} download />}
              >
                <Download className="size-4" />
                <span className="hidden md:inline">Download .nc</span>
              </Button>
            )}
            {network && isOwner(network.owner.username) && (
              <AssignProjectMenu
                kind="network"
                objectId={networkId}
                projectId={network.project_id}
                effectiveVisibility={network.effective_visibility}
                showLabel={false}
              />
            )}
          </>
        }
      >
        <span className="min-w-0 truncate text-panel font-medium">{network ? network.name || network.filename : "…"}</span>
        {/* Attached, the project decides the reach, so it is what the header
            states. Local mode has no reach to speak of. */}
        {network && project && deploymentMode !== "local" && (
          <span className="hidden shrink-0 text-xs text-muted-foreground md:inline">
            {reachLabel(network.effective_visibility, project.name)}
          </span>
        )}
      </IdentityBar>
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1">
          <NetworkLensBody networkId={networkId} />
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
