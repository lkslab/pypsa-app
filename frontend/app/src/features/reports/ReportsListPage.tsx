import { useMemo, useState } from "react"
import { FileText, MoreHorizontal, Plus, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { ListTable, type ListColumn } from "@/components/list-controls"
import { type ReportResponse } from "@/lib/api/client"
import { useAllReports } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { useAuth, useMayWrite } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import { openTab } from "@/stores/tabs"
import { createReport } from "./create"

const COLUMNS: ListColumn<ReportResponse>[] = [
  {
    value: "networks",
    label: "Networks",
    sortField: "networks",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => (r.network_ids.length ? `${r.network_ids.length}` : "none"),
  },
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (r) => r.owner.username },
  {
    value: "updated",
    label: "Updated",
    sortField: "updated_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => formatRelative(r.updated_at),
  },
]

/** Every report, whichever networks it is about — including the ones about none. */
export default function ReportsListPage() {
  const { readOnly } = useAuth()
  const mayWrite = useMayWrite()
  const { data, isLoading, error, refetch } = useAllReports()
  // The reports API neither paginates nor sorts, so ordering is this page's own.
  const [sortBy, setSortBy] = useState("updated_at")
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc")

  const rows = useMemo(() => {
    const key = (r: ReportResponse) =>
      sortBy === "name" ? r.name.toLowerCase() : sortBy === "networks" ? r.network_ids.length : r.updated_at
    return data && [...data].sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0) * (sortDir === "asc" ? 1 : -1))
  }, [data, sortBy, sortDir])

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-semibold tracking-tight">Reports</h1>
            <p className="text-sm text-muted-foreground">
              Documents about one network, or several compared side by side.
            </p>
          </div>
          <Button disabled={readOnly} onClick={() => void createReport()}>
            <Plus className="size-4" />
            New report
          </Button>
        </div>

        <ListTable
          columns={COLUMNS}
          rows={rows}
          isLoading={isLoading}
          error={error}
          errorLabel="reports"
          onRetry={refetch}
          primaryHeader="Name"
          primarySortField="name"
          sortBy={sortBy}
          sortDir={sortDir}
          onSort={(field) => {
            if (field === sortBy) setSortDir((d) => (d === "asc" ? "desc" : "asc"))
            else {
              setSortBy(field)
              setSortDir("desc")
            }
          }}
          rowKey={(r) => r.id}
          // Single click previews, double click keeps the tab.
          onRowClick={(r) => openTab({ kind: "report", reportId: r.id }, { preview: true })}
          onRowDoubleClick={(r) => openTab({ kind: "report", reportId: r.id })}
          renderPrimaryCell={(r) => (
            <div className="flex items-center gap-2">
              <FileText className="size-3.5 shrink-0 text-muted-foreground" />
              <span className="truncate font-medium">{r.name}</span>
            </div>
          )}
          rowMenu={(r) =>
            mayWrite(r.owner.username) && (
              <DropdownMenu>
                <DropdownMenuTrigger render={<Button variant="ghost" size="icon" className="size-7" />}>
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    variant="destructive"
                    onClick={() => showDialog({ kind: "deleteReport", id: r.id, label: r.name })}
                  >
                    <Trash2 className="size-4" />
                    Delete
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )
          }
          empty={
            <div className="flex flex-col items-center gap-4 text-center">
              <div>
                <p className="font-medium">No reports yet</p>
                <p className="text-sm text-muted-foreground">
                  A report is a document of charts and prose over the networks you attach to it.
                </p>
              </div>
              <Button disabled={readOnly} onClick={() => void createReport()}>
                <Plus className="size-4" />
                New report
              </Button>
            </div>
          }
        />
      </div>
    </div>
  )
}
