import { MoreHorizontal, Plus } from "lucide-react"
import { PypsaIcon } from "@/components/PypsaIcon"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Empty, ErrorState, Row, TitleAction } from "@/components/list-rows"
import { useAuth } from "@/stores/auth"
import { NETWORK_NAME_LOOKUP, useNetworks } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"
import { openTab, useFocusedNetworkId } from "@/stores/tabs"

/** Dock header actions for the networks tool. */
export function NetworksToolActions() {
  const { readOnly } = useAuth()
  return (
    <>
      <TitleAction
        label="Upload network"
        icon={Plus}
        disabled={readOnly}
        onClick={() => showDialog({ kind: "uploadNetwork" })}
      />
      <TitleAction
        label="Show all networks"
        icon={MoreHorizontal}
        onClick={() => openTab({ kind: "networks" })}
      />
    </>
  )
}

/** All networks, newest first — the explorer of this app. */
export default function NetworksTool() {
  const activeId = useFocusedNetworkId()
  const { data, isLoading, error, refetch } = useNetworks(NETWORK_NAME_LOOKUP)

  return (
    <ScrollArea className="h-full">
      <div className="pb-2">
        {isLoading && <Empty>Loading…</Empty>}
        {error && <ErrorState error={error} onRetry={refetch} />}
        {!isLoading && !error && !data?.data.length && <Empty>No networks yet.</Empty>}
        {data?.data.map((n) => (
          <Row
            key={n.id}
            active={n.id === activeId}
            // Single click previews, double click keeps the tab.
            onClick={() => openTab({ kind: "network", networkId: n.id }, { preview: true })}
            onDoubleClick={() => openTab({ kind: "network", networkId: n.id })}
            icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
            label={n.name || n.filename}
            title={n.filename}
          />
        ))}
      </div>
    </ScrollArea>
  )
}
