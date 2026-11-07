import { KeyRound, MoreHorizontal } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { ListTable, type ListColumn } from "@/components/list-controls"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import type { BackendResponse } from "@/lib/api/types"
import { useAdminBackends } from "@/lib/api/queries"
import { showDialog } from "@/stores/dialogs"

const BACKEND_COLUMNS: ListColumn<BackendResponse>[] = [
  {
    value: "active",
    label: "Active",
    cell: (b) =>
      b.is_active ? (
        <Badge variant="success">Active</Badge>
      ) : (
        <Badge variant="muted">Inactive</Badge>
      ),
  },
  {
    value: "created",
    label: "Created",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (b) => <DateTime value={b.created_at} variant="absolute" />,
  },
  {
    value: "access",
    label: "Access",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (b) => {
      const n = b.allowlist_user_ids.length
      return n === 0 ? "All members" : `${n} users`
    },
  },
]

export function BackendsTab() {
  const { data: backends, isPending } = useAdminBackends()

  return (
    <ListTable
      columns={BACKEND_COLUMNS}
      rows={backends}
      isLoading={isPending}
      primaryHeader="Name"
      rowKey={(b) => b.id}
      renderPrimaryCell={(b) => <span className="font-medium">{b.name}</span>}
      rowMenu={(b) => (
        <div className="flex justify-end">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<IconButton label="Backend actions" size="icon" className="size-7" />}
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem
                onClick={() => showDialog({ kind: "backend-allowlist", id: b.id, label: b.name })}
              >
                <KeyRound className="size-4" />
                Edit access
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      empty={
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
