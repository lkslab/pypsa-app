import { FileText, Plus } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { useOpenInProject } from "@/features/workspace/open"
import { useNetwork, useNetworkReports } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { openTab, useTabStore } from "@/stores/tabs"
import { createProjectReport } from "./create"

/**
 * The reports about the network in the active tab. Reports live in tabs of their
 * own, so this is the way back to them from the network being read.
 */
export function ReportsMenu({ networkId }: { networkId: string }) {
  const { readOnly } = useAuth()
  const { data: reports } = useNetworkReports(networkId)
  // Named after the network, so a list of these stays tellable apart.
  const { data: network } = useNetwork(networkId)
  const name = network && `${network.name || network.filename} report`
  // A report the project does not hold is sent to the projects list rather than
  // opened as a tab the membership gate would close again.
  const projectId = useTabStore((s) => s.activeProjectId)
  const open = useOpenInProject(projectId ?? undefined)
  // The menu renders inside a project tab, but the active project can lag on
  // first mount, so guard rather than assume one.
  const newReport = async () => {
    if (!projectId) return
    const report = await createProjectReport(projectId, [networkId], name)
    if (report) openTab({ kind: "report", reportId: report.id })
  }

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
          <DropdownMenuItem key={r.id} onClick={() => open({ kind: "report", reportId: r.id })}>
            <FileText />
            {r.name}
          </DropdownMenuItem>
        ))}
        {reports?.length ? <DropdownMenuSeparator /> : null}
        <DropdownMenuItem disabled={readOnly || !projectId} onClick={() => void newReport()}>
          <Plus />
          New report for this network
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
