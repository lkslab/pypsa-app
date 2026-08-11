import { FileText, Plus } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { useNetwork, useNetworkReports } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { openTab } from "@/stores/tabs"
import { createReport } from "./create"

/**
 * The reports about the network in the active tab. Reports live in tabs of their
 * own, so this is the way back to them from the network being read.
 */
export function ReportsMenu({ networkId }: { networkId: string }) {
  const { readOnly } = useAuth()
  const { data: reports } = useNetworkReports(networkId)
  // Named after the network, so a dock full of these stays tellable apart.
  const { data: network } = useNetwork(networkId)
  const name = network && `${network.name || network.filename} report`

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button
            variant="ghost"
            size="icon-sm"
            className="my-1 mr-1"
            aria-label="Reports about this network"
          />
        }
      >
        <FileText className="size-3.5" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {reports?.map((r) => (
          <DropdownMenuItem key={r.id} onClick={() => openTab({ kind: "report", reportId: r.id })}>
            <FileText />
            {r.name}
          </DropdownMenuItem>
        ))}
        {reports?.length ? <DropdownMenuSeparator /> : null}
        <DropdownMenuItem disabled={readOnly} onClick={() => void createReport([networkId], name)}>
          <Plus />
          New report for this network
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
