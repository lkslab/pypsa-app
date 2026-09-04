import {
  Ban,
  Check,
  KeyRound,
  Loader2,
  MoreHorizontal,
  Plus,
  Server,
  ShieldOff,
  Sliders,
  Trash2,
  User,
  X,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { AppTable } from "@/components/data-table/app-table"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/hooks/use-mobile"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { Spinner } from "@/components/ui/spinner"
import { TableSkeleton } from "@/components/skeletons"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import {
  FacetFilter,
  ListTable,
  Pager,
  SearchInput,
  type ListColumn,
} from "@/components/list-controls"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/stores/auth"
import type {
  BackendResponse,
  NetworkResponse,
  RunSummary,
  ServiceAccountResponse,
  UserResponse,
  UserRole,
} from "@/lib/api/client"
import { useMemo } from "react"
import {
  USER_ROLES,
  useAdminBackends,
  useAdminNetworks,
  useAdminRuns,
  useAdminUsers,
  useApproveUser,
  useDeactivateUser,
  useServiceAccounts,
  useSetUserRole,
} from "@/lib/api/queries"
import { useNavigate, useParams } from "react-router"
import { formatBytes, humanize } from "@/lib/format"
import { DateTime } from "@/components/date-time"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { showDialog } from "@/stores/dialogs"
import { RunStatusBadge } from "@/features/runs/status"

const RESOURCES = ["users", "service-accounts", "networks", "runs", "backends"] as const
type Resource = (typeof RESOURCES)[number]

/** Tab labels, where the slug does not read as a title on its own. */
const RESOURCE_LABELS: Partial<Record<Resource, string>> = { "service-accounts": "Service accounts" }

/** The same label capitalized in text rather than in CSS, for the tab title. */
const resourceLabel = (r: Resource): string => RESOURCE_LABELS[r] ?? r[0].toUpperCase() + r.slice(1)

const PAGE_SIZE = 25

const NETWORK_COLUMNS: ListColumn<NetworkResponse>[] = [
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (n) => n.owner.username },
  {
    value: "visibility",
    label: "Visibility",
    cell: (n) => <Badge variant="secondary">{humanize(n.visibility)}</Badge>,
  },
  { value: "size", label: "Size", sortField: "record_size", cell: (n) => formatBytes(n.record_size) },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (n) => <DateTime value={n.created_at} />,
  },
]

const RUN_COLUMNS: ListColumn<RunSummary>[] = [
  { value: "status", label: "Status", cell: (r) => <RunStatusBadge status={r.status} /> },
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (r) => r.owner.username },
  { value: "backend", label: "Backend", cellClassName: "text-sm", cell: (r) => r.backend.name },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => <DateTime value={r.created_at} />,
  },
]

/** Search, facets and paging shared by the two admin list tabs. */
function ListControls({
  placeholder,
  search,
  onSearch,
  filtered,
  onReset,
  isFetching,
  children,
}: {
  placeholder: string
  search: string
  onSearch: (v: string) => void
  filtered: boolean
  onReset: () => void
  isFetching: boolean
  children?: React.ReactNode
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 px-3 py-2">
      {isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
      <div className="ml-auto flex flex-wrap items-center gap-2">
        <SearchInput
          className="w-56"
          inputClassName="h-8"
          placeholder={placeholder}
          value={search}
          onChange={onSearch}
        />
        {children}
        {filtered && (
          <Button variant="ghost" size="sm" onClick={onReset}>
            <X />
            Reset
          </Button>
        )}
      </div>
    </div>
  )
}

/** A right-aligned toolbar above an admin table, for its one create action. */
function TabToolbar({ children }: { children: React.ReactNode }) {
  return <div className="flex items-center justify-end border-b px-3 py-2">{children}</div>
}

function UsersTab() {
  const { data, isLoading } = useAdminUsers()
  const setUserRole = useSetUserRole()
  const approveUser = useApproveUser()
  const deactivateUser = useDeactivateUser()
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
            <div className="flex justify-end">
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={<IconButton label="User actions" size="icon" className="size-7" />}
                >
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {u.role === "pending" ? (
                    <>
                      <DropdownMenuItem onClick={() => approveUser.mutate(u.id)}>
                        <Check className="size-4" />
                        Approve
                      </DropdownMenuItem>
                      <DropdownMenuItem onClick={() => deactivateUser.mutate(u.id)}>
                        <X className="size-4" />
                        Reject
                      </DropdownMenuItem>
                    </>
                  ) : (
                    <DropdownMenuItem onClick={() => deactivateUser.mutate(u.id)}>
                      <Ban className="size-4" />
                      Deactivate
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
    [setUserRole, approveUser, deactivateUser],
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

const SERVICE_ACCOUNT_COLUMNS: DataTableColumnDef<ServiceAccountResponse>[] = [
  {
    id: "name",
    accessorKey: "name",
    header: "Name",
    cell: ({ row }) => <span className="font-medium">{row.original.name}</span>,
  },
  {
    id: "key",
    header: "Key",
    cell: ({ row }) => <span className="font-mono text-xs">{row.original.key_prefix}…</span>,
  },
  {
    id: "last_used",
    accessorKey: "last_used_at",
    header: "Last used",
    cell: ({ row }) => (
      <span className="text-sm text-muted-foreground">
        <DateTime value={row.original.last_used_at} />
      </span>
    ),
  },
  {
    id: "expires",
    accessorKey: "expires_at",
    header: "Expires",
    cell: ({ row }) =>
      row.original.expires_at ? (
        <span className="text-sm text-muted-foreground">
          <DateTime value={row.original.expires_at} variant="absolute" />
        </span>
      ) : (
        <span className="text-sm text-muted-foreground">never</span>
      ),
  },
  {
    id: "backends",
    header: "Backends",
    cell: ({ row }) => (
      <span className="text-sm text-muted-foreground">
        {row.original.backends.length ? row.original.backends.map((b) => b.name).join(", ") : "none"}
      </span>
    ),
  },
  {
    id: "actions",
    header: () => null,
    cell: ({ row }) => {
      const a = row.original
      return (
        <div className="flex justify-end">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<IconButton label="Service account actions" size="icon" className="size-7" />}
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem
                onClick={() =>
                  showDialog({
                    kind: "editServiceAccountBackends",
                    id: a.id,
                    label: a.name,
                    backendIds: a.backends.map((b) => b.id),
                  })
                }
              >
                <Sliders className="size-4" />
                Edit backends
              </DropdownMenuItem>
              <DropdownMenuItem
                variant="destructive"
                onClick={() => showDialog({ kind: "deleteServiceAccount", id: a.id, label: a.name })}
              >
                <Trash2 className="size-4" />
                Delete service account
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )
    },
  },
]

function ServiceAccountsTab() {
  const { data, isLoading } = useServiceAccounts()

  if (isLoading) return <TableSkeleton rows={5} columns={6} />

  return (
    <>
      <TabToolbar>
        <Button size="sm" onClick={() => showDialog({ kind: "createServiceAccount" })}>
          <Plus className="size-4" />
          Create service account
        </Button>
      </TabToolbar>
      <AppTable<ServiceAccountResponse>
        columns={SERVICE_ACCOUNT_COLUMNS}
        data={data ?? []}
        emptyState={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyDescription>No service accounts yet.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
      />
    </>
  )
}

// NetworksTab and RunsTab below are the same useListState -> ListControls
// -> ListTable -> ListFooter pipeline with different columns, hook and facet count;
// extract a shared component with a facets slot when a third admin list arrives.
function NetworksTab() {
  const navigate = useNavigate()
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "admin:networks",
    NETWORK_COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["owner"] },
  )
  const { search, offset, sortBy, sortDir, owner } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminNetworks(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)
  const ownerOptions = (data?.meta.owners ?? []).map((u) => ({ value: u.username, label: u.username }))

  return (
    <>
      <ListControls
        placeholder="Search networks…"
        search={search}
        onSearch={(v) => setList({ search: v, offset: 0 })}
        filtered={filtered}
        onReset={clearFilters}
        isFetching={isFetching}
      >
        <FacetFilter
          title="Owner"
          icon={User}
          options={ownerOptions}
          selected={owner}
          onChange={(v) => setList({ owner: v, offset: 0 })}
        />
      </ListControls>
      <ListTable
        columns={visibleColumns}
        rows={data?.data}
        isLoading={isLoading}
        error={error}
        errorLabel="networks"
        onRetry={() => void refetch()}
        primaryHeader="Network"
        primarySortField="name"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(n) => n.id}
        onRowClick={(n) => navigate(`/networks/${n.id}`)}
        renderPrimaryCell={(n) => (
          <button
            className="truncate font-medium hover:underline"
            onClick={() => navigate(`/networks/${n.id}`)}
          >
            {n.name || n.filename}
          </button>
        )}
        rowMenu={(n) => (
          <IconButton
            label="Delete network"
            size="icon"
            className="size-7"
            onClick={() =>
              showDialog({ kind: "deleteNetwork", id: n.id, label: n.name || n.filename, admin: true })
            }
          >
            <Trash2 className="size-4" />
          </IconButton>
        )}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyDescription>No networks on this server.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
        filteredEmpty={
          filtered ? (
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyDescription>No networks match this filter.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : undefined
        }
      />
      <ListFooter count={total} noun="network" offset={offset} onOffset={(o) => setList({ offset: o })} />
    </>
  )
}

function RunsTab() {
  const navigate = useNavigate()
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "admin:runs",
    RUN_COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["status", "backend"] },
  )
  const { search, offset, sortBy, sortDir, status, backend } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminRuns(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)
  const statusOptions = (data?.meta.statuses ?? []).map((s) => ({ value: s, label: humanize(s) }))
  const backendOptions = (data?.meta.backends ?? []).map((b) => ({ value: b.id, label: b.name }))

  return (
    <>
      <ListControls
        placeholder="Search runs…"
        search={search}
        onSearch={(v) => setList({ search: v, offset: 0 })}
        filtered={filtered}
        onReset={clearFilters}
        isFetching={isFetching}
      >
        <FacetFilter
          title="Status"
          options={statusOptions}
          selected={status}
          onChange={(v) => setList({ status: v, offset: 0 })}
        />
        <FacetFilter
          title="Backend"
          icon={Server}
          options={backendOptions}
          selected={backend}
          onChange={(v) => setList({ backend: v, offset: 0 })}
        />
      </ListControls>
      <ListTable
        columns={visibleColumns}
        rows={data?.data}
        isLoading={isLoading}
        error={error}
        errorLabel="runs"
        onRetry={() => void refetch()}
        primaryHeader="Workflow"
        primarySortField="workflow"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(r) => r.id}
        onRowClick={(r) => navigate(`/runs/${r.id}`)}
        renderPrimaryCell={(r) => (
          <button
            className="max-w-72 truncate font-medium hover:underline"
            onClick={() => navigate(`/runs/${r.id}`)}
          >
            {r.workflow}
          </button>
        )}
        rowMenu={(r) => (
          <IconButton
            label="Delete run"
            size="icon"
            className="size-7"
            onClick={() => showDialog({ kind: "deleteRun", id: r.id, label: r.workflow, admin: true })}
          >
            <Trash2 className="size-4" />
          </IconButton>
        )}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyDescription>No runs on this server.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
        filteredEmpty={
          filtered ? (
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyDescription>No runs match this filter.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : undefined
        }
      />
      <ListFooter count={total} noun="run" offset={offset} onOffset={(o) => setList({ offset: o })} />
    </>
  )
}

function ListFooter({
  count,
  noun,
  offset,
  onOffset,
}: {
  count: number
  noun: string
  offset: number
  onOffset: (offset: number) => void
}) {
  return (
    <div className="flex items-center justify-between px-3 py-2 text-sm text-muted-foreground">
      <span>
        {count} {noun}
        {count === 1 ? "" : "s"}
      </span>
      <Pager offset={offset} pageSize={PAGE_SIZE} total={count} onOffset={onOffset} />
    </div>
  )
}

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

function BackendsTab() {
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

export default function AdminPage() {
  const { resource = "users" } = useParams()
  const navigate = useNavigate()
  const { canAdminister, mode } = useAuth()
  const active = (RESOURCES as readonly string[]).includes(resource) ? (resource as Resource) : "users"

  // Nothing to name for someone who is being turned away. The shell's Admin
  // baseline stands over the access-denied state.
  useDocumentTitle(canAdminister ? `Admin · ${resourceLabel(active)}` : undefined)

  if (mode === "loading") return null
  if (!canAdminister)
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <ShieldOff />
          </EmptyMedia>
          <EmptyTitle>Access denied</EmptyTitle>
          <EmptyDescription>You do not have access to administration.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-6xl flex-col gap-8 px-6 py-10">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Administration</h1>
          <p className="text-sm text-muted-foreground">
            Every account, network, run and backend on this server.
          </p>
        </div>

        <div className="flex flex-col gap-3">
          <Tabs
            value={active}
            onValueChange={(r) => navigate(`/admin/${r}`)}
            className="overflow-x-auto"
          >
            <TabsList variant="line">
              {RESOURCES.map((r) => (
                <TabsTrigger key={r} value={r}>
                  {resourceLabel(r)}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          {active === "users" && (
            <Card className="gap-0 py-0">
              <UsersTab />
            </Card>
          )}
          {active === "service-accounts" && (
            <Card className="gap-0 py-0">
              <ServiceAccountsTab />
            </Card>
          )}
          {active === "networks" && <NetworksTab />}
          {active === "runs" && <RunsTab />}
          {active === "backends" && (
            <Card className="gap-0 py-0">
              <BackendsTab />
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}
