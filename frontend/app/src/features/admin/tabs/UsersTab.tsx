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
  Wallet,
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
import { ListPage } from "@/components/list-page"
import type { ListColumn } from "@/components/list-controls"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { humanize } from "@/lib/format"
import { BALANCE_TONE_CLASS, balanceTone } from "@/features/usage"
import { useMoney } from "@/lib/use-money"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import type { UserResponse } from "@/lib/api/types"
import {
  type UserStatus,
  adminUsersQuery,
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

const BALANCE_COLUMN: ListColumn<UserResponse> = {
  value: "balance",
  label: "Balance",
  className: "text-right",
  cell: (u) => <UserBalance balance={u.balance ?? null} />,
}

function UserBalance({ balance }: { balance: number | null }) {
  const money = useMoney()
  if (balance === null) return <span className="text-muted-foreground">–</span>
  return (
    <span className={cn("tabular-nums", BALANCE_TONE_CLASS[balanceTone(balance, null)])}>
      {money(balance)}
    </span>
  )
}

const USER_COLUMNS: ListColumn<UserResponse>[] = [
  {
    value: "email",
    label: "Email",
    className: "hidden md:table-cell",
    cellClassName: "text-muted-foreground",
    sortField: "email",
    cell: (u) => u.email ?? "–",
  },
  {
    value: "role",
    label: "Role",
    sortField: "role",
    cell: (u) => <Badge variant="outline">{humanize(u.role)}</Badge>,
  },
  {
    value: "status",
    label: "Status",
    cell: (u) => {
      const status = u.status as UserStatus
      return <Badge variant={STATUS_VARIANT[status]}>{humanize(status)}</Badge>
    },
  },
  {
    value: "last_login",
    label: "Last login",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    sortField: "last_login",
    cell: (u) => <DateTime value={u.last_login} />,
  },
]

export function UsersTab() {
  const setUserRole = useSetUserRole()
  const approveUser = useApproveUser()
  const disableUser = useDisableUser()
  const enableUser = useEnableUser()
  const billing = useAuth().version?.billing ?? false

  return (
    <ListPage
      storageKey="admin:users"
      query={adminUsersQuery}
      columns={billing ? [...USER_COLUMNS, BALANCE_COLUMN] : USER_COLUMNS}
      sort={{ by: "created_at", dir: "desc" }}
      noun="user"
      searchPlaceholder="Search users…"
      primary={{
        header: "User",
        sortField: "username",
        cell: (u) => <span className="font-medium">{u.username}</span>,
      }}
      rowKey={(u) => u.id}
      toolbar={
        <Button size="sm" onClick={() => showDialog({ kind: "create-user" })}>
          <Plus className="size-4" />
          Create user
        </Button>
      }
      rowMenu={(u) => (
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
              {billing && (
                <DropdownMenuItem
                  onClick={() => showDialog({ kind: "user-wallet", id: u.id, label: u.username })}
                >
                  <Wallet className="size-4" />
                  Wallet
                </DropdownMenuItem>
              )}
              <DropdownMenuItem
                onClick={() => showDialog({ kind: "reset-password", id: u.id, label: u.username })}
              >
                <KeyRound className="size-4" />
                Reset password
              </DropdownMenuItem>
              <DropdownMenuItem
                variant="destructive"
                onClick={() => showDialog({ kind: "delete-user", id: u.id, label: u.username })}
              >
                <Trash2 className="size-4" />
                Delete user
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      empty={{ title: "No users." }}
      filteredEmpty="No users match this filter."
    />
  )
}
