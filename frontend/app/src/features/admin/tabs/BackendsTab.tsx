import { KeyRound, MoreHorizontal } from "lucide-react"
import { useMemo } from "react"
import { Badge } from "@/components/ui/badge"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { AppTable } from "@/components/data-table/app-table"
import { IconButton } from "@/components/icon-button"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { DateTime } from "@/components/date-time"
import { useIsMobile } from "@/hooks/use-mobile"
import type { BackendResponse } from "@/lib/api/client"
import { useAdminBackends } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"

const ALL_BACKEND_COLUMNS: DataTableColumnDef<BackendResponse>[] = [
  {
    id: "name",
    accessorKey: "name",
    header: "Name",
    cell: ({ row }) => <span className="font-medium">{row.original.name}</span>,
  },
  {
    id: "active",
    header: "Active",
    cell: ({ row }) =>
      row.original.is_active ? (
        <Badge variant="success">Active</Badge>
      ) : (
        <Badge variant="muted">Inactive</Badge>
      ),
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
  {
    id: "access",
    header: "Access",
    cell: ({ row }) => {
      const n = row.original.allowlist_user_ids.length
      return (
        <span className="text-sm text-muted-foreground">
          {n === 0 ? "All members" : `${n} users`}
        </span>
      )
    },
  },
  {
    id: "actions",
    header: () => null,
    cell: ({ row }) => {
      const backend = row.original
      return (
        <div className="flex justify-end">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<IconButton label="Backend actions" size="icon" className="size-7" />}
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem
                onClick={() => showDialog({ kind: "backendAllowlist", id: backend.id, label: backend.name })}
              >
                <KeyRound className="size-4" />
                Edit access
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )
    },
  },
]

export function BackendsTab() {
  const { data: backends, isLoading } = useAdminBackends()
  // Secondary columns hide below md (DESIGN.md §8); AppTable has no per-column
  // responsive classes, so the columns themselves drop out.
  const isMobile = useIsMobile()
  const columns = useMemo(
    () =>
      isMobile
        ? ALL_BACKEND_COLUMNS.filter((c) => c.id !== "created" && c.id !== "access")
        : ALL_BACKEND_COLUMNS,
    [isMobile],
  )

  if (isLoading) return <Spinner className="py-8" />

  return (
    <AppTable<BackendResponse>
      columns={columns}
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
