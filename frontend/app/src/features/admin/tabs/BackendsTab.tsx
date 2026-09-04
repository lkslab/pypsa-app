import { Badge } from "@/components/ui/badge"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { AppTable } from "@/components/data-table/app-table"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { DateTime } from "@/components/date-time"
import type { BackendResponse } from "@/lib/api/client"
import { useAdminBackends } from "@/lib/api/queries"

const BACKEND_COLUMNS: DataTableColumnDef<BackendResponse>[] = [
  {
    id: "name",
    accessorKey: "name",
    header: "Name",
    cell: ({ row }) => <span className="font-medium">{row.original.name}</span>,
  },
  {
    id: "url",
    accessorKey: "url",
    header: "URL",
    cell: ({ row }) => <span className="font-mono text-xs">{row.original.url}</span>,
  },
  {
    id: "active",
    header: "Active",
    cell: ({ row }) =>
      row.original.is_active ? <Badge>active</Badge> : <Badge variant="secondary">inactive</Badge>,
  },
  {
    id: "created",
    accessorKey: "created_at",
    header: "Created",
    cell: ({ row }) => (
      <span className="text-sm text-muted-foreground">
        <DateTime value={row.original.created_at} variant="absolute" />
      </span>
    ),
  },
]

export function BackendsTab() {
  const { data: backends, isLoading } = useAdminBackends()

  if (isLoading) return <Spinner className="py-8" />

  return (
    <AppTable<BackendResponse>
      columns={BACKEND_COLUMNS}
      data={backends ?? []}
      emptyState={
        <Empty className="border-0 py-0">
          <EmptyHeader>
            <EmptyDescription>
              No backends configured. Add one in the server configuration.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      }
    />
  )
}
