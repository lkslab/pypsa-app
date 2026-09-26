import { useMemo } from "react"
import {
  Ban,
  Check,
  KeyRound,
  MoreHorizontal,
  Plus,
  RotateCcw,
  ShieldCheck,
  Trash2,
  User as UserIcon,
  X,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { AppTable } from "@/components/data-table/app-table"
import { IconButton } from "@/components/icon-button"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { TableSkeleton } from "@/components/skeletons"
import { DateTime } from "@/components/date-time"
import { useIsMobile } from "@/hooks/use-mobile"
import { humanize } from "@/lib/format"
import { showDialog } from "@/stores/dialogs"
import type { UserResponse } from "@/lib/api/client"
import {
  type UserStatus,
  useAdminUsers,
  useApproveUser,
  useDisableUser,
  useEnableUser,
  useSetUserRole,
} from "@/lib/api/queries"

/** Badge tint per lifecycle state, so pending/disabled read as distinct from active at a glance. */
const STATUS_VARIANT: Record<UserStatus, BadgeVariant> = {
  pending: "secondary",
  active: "success",
  disabled: "destructive",
}

/** A right-aligned toolbar above an admin table, for its one create action. */
function TabToolbar({ children }: { children: React.ReactNode }) {
  return <div className="flex items-center justify-end border-b px-3 py-2">{children}</div>
}

export function UsersTab() {
  const { data, isLoading } = useAdminUsers()
  const setUserRole = useSetUserRole()
  const approveUser = useApproveUser()
  const disableUser = useDisableUser()
  const enableUser = useEnableUser()
  // Secondary columns hide below md (DESIGN.md §8); AppTable has no per-column
  // responsive classes, so the columns themselves drop out.
  const isMobile = useIsMobile()

  const allColumns = useMemo<DataTableColumnDef<UserResponse>[]>(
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
        accessorKey: "role",
        header: "Role",
        cell: ({ row }) => <Badge variant="outline">{humanize(row.original.role)}</Badge>,
      },
      {
        id: "status",
        accessorKey: "status",
        header: "Status",
        cell: ({ row }) => {
          const status = row.original.status as UserStatus
          return <Badge variant={STATUS_VARIANT[status]}>{humanize(status)}</Badge>
        },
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
            <div className="flex justify-end">
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={<IconButton label="User actions" size="icon" className="size-7" />}
                >
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    onClick={() =>
                      setUserRole.mutate({
                        userId: u.id,
                        role: u.role === "admin" ? "member" : "admin",
                      })
                    }
                  >
                    {u.role === "admin" ? (
                      <UserIcon className="size-4" />
                    ) : (
                      <ShieldCheck className="size-4" />
                    )}
                    {u.role === "admin" ? "Make member" : "Make admin"}
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  {u.status === "pending" && (
                    <>
                      <DropdownMenuItem onClick={() => approveUser.mutate(u.id)}>
                        <Check className="size-4" />
                        Approve
                      </DropdownMenuItem>
                      <DropdownMenuItem onClick={() => disableUser.mutate(u.id)}>
                        <X className="size-4" />
                        Reject
                      </DropdownMenuItem>
                    </>
                  )}
                  {u.status === "active" && (
                    <DropdownMenuItem onClick={() => disableUser.mutate(u.id)}>
                      <Ban className="size-4" />
                      Disable
                    </DropdownMenuItem>
                  )}
                  {u.status === "disabled" && (
                    <DropdownMenuItem onClick={() => enableUser.mutate(u.id)}>
                      <RotateCcw className="size-4" />
                      Enable
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    onClick={() => showDialog({ kind: "resetPassword", id: u.id, label: u.username })}
                  >
                    <KeyRound className="size-4" />
                    Reset password
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    variant="destructive"
                    onClick={() => showDialog({ kind: "deleteUser", id: u.id, label: u.username })}
                  >
                    <Trash2 className="size-4" />
                    Delete user
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )
        },
      },
    ],
    [setUserRole, approveUser, disableUser, enableUser],
  )
  const columns = isMobile
    ? allColumns.filter((c) => c.id !== "email" && c.id !== "last_login")
    : allColumns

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
