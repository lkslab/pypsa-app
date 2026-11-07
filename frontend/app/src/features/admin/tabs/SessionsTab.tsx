import { MoreHorizontal, Trash2 } from "lucide-react"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { ListColumn } from "@/components/list-controls"
import { ListPage } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { showDialog } from "@/stores/dialogs"
import type { AgentSessionAdminResponse } from "@/lib/api/types"
import { adminSessionsQuery } from "@/lib/api/queries"

// Only ids, not names, come back for project and user, so the columns show them raw.
const SESSION_COLUMNS: ListColumn<AgentSessionAdminResponse>[] = [
  {
    value: "project",
    label: "Project",
    cellClassName: "font-mono text-xs text-muted-foreground",
    cell: (s) => s.project_id,
  },
  {
    value: "user",
    label: "User",
    cellClassName: "font-mono text-xs text-muted-foreground",
    cell: (s) => s.user_id,
  },
  {
    value: "updated",
    label: "Updated",
    sortField: "updated_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (s) => <DateTime value={s.updated_at} />,
  },
]

export function SessionsTab() {
  return (
    <ListPage
      storageKey="admin:sessions"
      query={adminSessionsQuery}
      columns={SESSION_COLUMNS}
      sort={{ by: "updated_at" }}
      noun="session"
      searchPlaceholder="Search sessions…"
      primary={{
        header: "Name",
        sortField: "name",
        cell: (s) => <span className="truncate font-medium">{s.name}</span>,
      }}
      rowKey={(s) => s.id}
      rowMenu={(s) => (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<IconButton label="Session actions" size="icon" className="size-7" />}
          >
            <MoreHorizontal className="size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem
              variant="destructive"
              onClick={() =>
                showDialog({ kind: "delete-session", id: s.id, label: s.name, admin: true })
              }
            >
              <Trash2 className="size-4" />
              Delete session
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      empty={{
        title: "No assistant sessions",
        description: "Sessions appear once someone starts a chat in a project.",
      }}
      filteredEmpty="No sessions match this filter."
    />
  )
}
