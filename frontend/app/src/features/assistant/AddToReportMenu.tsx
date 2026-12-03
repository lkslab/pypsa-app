/** "Add to report" menu for a chart pill's extra slot, appending `block` to the chosen report. */
import { useState } from "react"
import { useNavigate } from "react-router"
import { useQueryClient } from "@tanstack/react-query"
import { FilePlus2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  createProjectReport,
  showApiError,
  toast,
  useAppendReport,
  useProject,
  useProjectContents,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { tabHref, viewContext } from "@/workspace"

interface ReportRef {
  id: string
  name: string
  updated_at: string
}

/** Focused report tab, then open report tabs in tab order, then the rest newest first. */
function orderReports(reports: ReportRef[], projectId: string): ReportRef[] {
  const { focused, open } = viewContext(projectId)
  const byId = new Map(reports.map((r) => [r.id, r]))
  const ordered: ReportRef[] = []
  const take = (id: string) => {
    const report = byId.get(id)
    if (!report) return
    byId.delete(id)
    ordered.push(report)
  }
  for (const ref of [focused, ...(open ?? [])]) if (ref?.kind === "report") take(ref.id)
  const rest = [...byId.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at))
  return [...ordered, ...rest]
}

/** Mounted only while the menu is open, so the tab order is read fresh each time. */
function ReportItems({
  projectId,
  reports,
  onPick,
  onNew,
}: {
  projectId: string
  reports: ReportRef[]
  onPick: (reportId: string) => void
  onNew: () => void
}) {
  return (
    <>
      {orderReports(reports, projectId).map((r) => (
        <DropdownMenuItem key={r.id} onClick={() => onPick(r.id)}>
          {r.name}
        </DropdownMenuItem>
      ))}
      {reports.length > 0 && <DropdownMenuSeparator />}
      <DropdownMenuItem onClick={onNew}>Create report…</DropdownMenuItem>
    </>
  )
}

export function AddToReportMenu({ projectId, block }: { projectId: string; block: string }) {
  const { data: project } = useProject(projectId)
  const { data: contents } = useProjectContents(projectId)
  const qc = useQueryClient()
  const navigate = useNavigate()
  const append = useAppendReport()
  const [creating, setCreating] = useState(false)
  if (!project || !canEdit(project.effective_role)) return null

  const add = (reportId: string) =>
    append.mutate(
      { reportId, markdown: block },
      {
        onSuccess: ({ report, appended }) =>
          toast.success(`${appended ? "Added to" : "Already in"} ${report.name}`, {
            action: {
              label: "Open",
              onClick: () =>
                navigate(
                  tabHref({ kind: "report", reportId: report.id, projectId: report.project_id }),
                ),
            },
          }),
        onError: showApiError,
      },
    )

  const addToNew = async () => {
    setCreating(true)
    try {
      const report = await createProjectReport(qc, projectId)
      if (report) add(report.id)
    } finally {
      setCreating(false)
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <IconButton label="Add to report" type="button" disabled={append.isPending || creating} />
        }
      >
        <FilePlus2 className="size-3.5" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <ReportItems
          projectId={projectId}
          reports={contents?.reports ?? []}
          onPick={add}
          onNew={() => void addToNew()}
        />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
