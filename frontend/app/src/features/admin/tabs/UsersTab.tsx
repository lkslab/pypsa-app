import { useMemo } from "react"
import { Ban, Check, KeyRound, Plus, Trash2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { AppTable } from "@/components/data-table/app-table"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { TableSkeleton } from "@/components/skeletons"
import { DateTime } from "@/components/date-time"
import { humanize } from "@/lib/format"
import { showDialog } from "@/stores/dialogs"
import type { UserResponse, UserRole } from "@/lib/api/client"
import { USER_ROLES, useAdminUsers, useApproveUser, useDeactivateUser, useSetUserRole } from "@/lib/api/queries"

/** A right-aligned toolbar above an admin table, for its one create action. */
function TabToolbar({ children }: { children: React.ReactNode }) {
  return <div className="flex items-center justify-end border-b px-3 py-2">{children}</div>
}

export function UsersTab() {
  const { data, isLoading } = useAdminUsers()
  const setUserRole = useSetUserRole()
  const approveUser = useApproveUser()
  const deactivateUser = useDeactivateUser()

  const columns = useMemo<DataTableColumnDef<UserResponse>[]>(
    () => [
      {
        id: "user",
        accessorKey: "username",
        header: "User",
        cell: ({ row }) => <span className="font-medium">{row.original.username}</span>,
      },
      {
        id: "email",
        accessorKey: "email",
        header: "Email",
        cell: ({ row }) => (
          <span className="text-muted-foreground">{row.original.email ?? "–"}</span>
        ),
      },
      {
        id: "role",
        header: "Role",
        cell: ({ row }) => (
          <ToggleGroup
            variant="outline"
            size="sm"
            value={[row.original.role]}
            onValueChange={(v) =>
              v[0] && setUserRole.mutate({ userId: row.original.id, role: v[0] as UserRole })
            }
            aria-label={`Role for ${row.original.username}`}
          >
            {USER_ROLES.map((r) => (
              <ToggleGroupItem key={r} value={r}>
                {humanize(r)}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        ),
      },
      {
        id: "last_login",
        accessorKey: "last_login",
        header: "Last login",
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">
            <DateTime value={row.original.last_login} />
          </span>
        ),
      },
      {
        id: "actions",
        header: () => null,
        cell: ({ row }) => {
          const u = row.original
          return (
            <div className="flex items-center justify-end gap-1">
              {u.role === "pending" ? (
                <>
                  <Button
                    variant="outline"
                    size="icon"
                    className="size-7"
                    aria-label="Approve user"
                    onClick={() => approveUser.mutate(u.id)}
                  >
                    <Check className="size-4" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon"
                    className="size-7"
                    aria-label="Reject user"
                    onClick={() => deactivateUser.mutate(u.id)}
                  >
                    <X className="size-4" />
                  </Button>
                </>
              ) : (
                <Button
                  variant="ghost"
                  size="icon"
                  className="size-7"
                  aria-label="Deactivate user"
                  onClick={() => deactivateUser.mutate(u.id)}
                >
                  <Ban className="size-4" />
                </Button>
              )}
              <Button
                variant="ghost"
                size="icon"
                className="size-7"
                aria-label="Reset password"
                onClick={() => showDialog({ kind: "resetPassword", id: u.id, label: u.username })}
              >
                <KeyRound className="size-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className="size-7"
                aria-label="Delete user"
                onClick={() => showDialog({ kind: "deleteUser", id: u.id, label: u.username })}
              >
                <Trash2 className="size-4" />
              </Button>
            </div>
          )
        },
      },
    ],
    [setUserRole, approveUser, deactivateUser],
  )

  if (isLoading) return <TableSkeleton rows={5} columns={5} />

  return (
    <>
      <TabToolbar>
        <Button size="sm" onClick={() => showDialog({ kind: "createUser" })}>
          <Plus className="size-4" />
          Create user
        </Button>
      </TabToolbar>
      <AppTable<UserResponse> columns={columns} data={data?.data ?? []} />
    </>
  )
}
