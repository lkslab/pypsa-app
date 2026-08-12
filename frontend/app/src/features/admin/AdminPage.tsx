import { Check, Loader2, Server, Trash2, User, X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import {
  FacetFilter,
  ListTable,
  Pager,
  SearchInput,
  type ListColumn,
} from "@/components/list-controls"
import { Denied } from "@/components/Denied"
import { useAuth } from "@/stores/auth"
import { type NetworkResponse, type RunSummary, type UserRole } from "@/lib/api/client"
import {
  USER_ROLES,
  useAdminBackends,
  useAdminNetworks,
  useAdminRuns,
  useAdminUsers,
  useApproveUser,
  useSetUserRole,
} from "@/lib/api/queries"
import { useNavigate, useParams } from "react-router"
import { formatBytes, formatDate, formatRelative } from "@/lib/format"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { showDialog } from "@/stores/dialogs"
import { RunStatusBadge } from "@/features/runs/status"

const RESOURCES = ["users", "networks", "runs", "backends"] as const
type Resource = (typeof RESOURCES)[number]

const PAGE_SIZE = 25

const NETWORK_COLUMNS: ListColumn<NetworkResponse>[] = [
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (n) => n.owner.username },
  {
    value: "visibility",
    label: "Visibility",
    cell: (n) => <Badge variant="secondary">{n.visibility}</Badge>,
  },
  { value: "size", label: "Size", sortField: "file_size", cell: (n) => formatBytes(n.file_size) },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (n) => formatRelative(n.created_at),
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
    cell: (r) => formatRelative(r.created_at),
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

function UsersTab() {
  const { data, isLoading } = useAdminUsers()
  const setUserRole = useSetUserRole()
  const approveUser = useApproveUser()

  if (isLoading) return <Spinner className="py-8" />

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>User</TableHead>
          <TableHead>Email</TableHead>
          <TableHead>Role</TableHead>
          <TableHead>Last login</TableHead>
          <TableHead className="w-24" />
        </TableRow>
      </TableHeader>
      <TableBody>
        {data?.data.map((u) => (
          <TableRow key={u.id}>
            <TableCell className="font-medium">{u.username}</TableCell>
            <TableCell className="text-muted-foreground">{u.email ?? "–"}</TableCell>
            <TableCell>
              <Select
                value={u.role}
                onValueChange={(role) => setUserRole.mutate({ userId: u.id, role: role as UserRole })}
              >
                <SelectTrigger size="sm" className="w-28">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {USER_ROLES.map((r) => (
                    <SelectItem key={r} value={r}>
                      {r}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </TableCell>
            <TableCell className="text-sm text-muted-foreground">{formatRelative(u.last_login)}</TableCell>
            <TableCell>
              <div className="flex items-center gap-1">
                {u.role === "pending" && (
                  <Button
                    variant="outline"
                    size="icon"
                    className="size-7"
                    aria-label="Approve user"
                    onClick={() => approveUser.mutate(u.id)}
                  >
                    <Check className="size-4" />
                  </Button>
                )}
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
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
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
  const { data, isLoading, isFetching, error } = useAdminNetworks(params)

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
        primaryHeader="Network"
        primarySortField="name"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(n) => n.id}
        onRowDoubleClick={(n) => navigate(`/workspace/networks/${n.id}`)}
        renderPrimaryCell={(n) => (
          <button
            className="truncate font-medium hover:underline"
            onClick={() => navigate(`/workspace/networks/${n.id}`)}
          >
            {n.name || n.filename}
          </button>
        )}
        rowMenu={(n) => (
          <Button
            variant="ghost"
            size="icon"
            className="size-7"
            aria-label="Delete network"
            onClick={() =>
              showDialog({ kind: "deleteNetwork", id: n.id, label: n.name || n.filename, admin: true })
            }
          >
            <Trash2 className="size-4" />
          </Button>
        )}
        empty={<p className="text-center text-muted-foreground">No networks on this server.</p>}
        filteredEmpty={
          filtered ? (
            <p className="text-center text-muted-foreground">No networks match this filter.</p>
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
  const { data, isLoading, isFetching, error } = useAdminRuns(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)
  const statusOptions = (data?.meta.statuses ?? []).map((s) => ({ value: s, label: s }))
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
        primaryHeader="Workflow"
        primarySortField="workflow"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(r) => r.id}
        onRowDoubleClick={(r) => navigate(`/runs/${r.id}`)}
        renderPrimaryCell={(r) => (
          <button
            className="max-w-72 truncate font-medium hover:underline"
            onClick={() => navigate(`/runs/${r.id}`)}
          >
            {r.workflow}
          </button>
        )}
        rowMenu={(r) => (
          <Button
            variant="ghost"
            size="icon"
            className="size-7"
            aria-label="Delete run"
            onClick={() => showDialog({ kind: "deleteRun", id: r.id, label: r.workflow, admin: true })}
          >
            <Trash2 className="size-4" />
          </Button>
        )}
        empty={<p className="text-center text-muted-foreground">No runs on this server.</p>}
        filteredEmpty={
          filtered ? (
            <p className="text-center text-muted-foreground">No runs match this filter.</p>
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

function BackendsTab() {
  const { data: backends, isLoading } = useAdminBackends()

  if (isLoading) return <Spinner className="py-8" />

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Name</TableHead>
          <TableHead>URL</TableHead>
          <TableHead>Active</TableHead>
          <TableHead>Created</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {(backends ?? []).map((b) => (
          <TableRow key={b.id}>
            <TableCell className="font-medium">{b.name}</TableCell>
            <TableCell className="font-mono text-xs">{b.url}</TableCell>
            <TableCell>
              {b.is_active ? <Badge>active</Badge> : <Badge variant="secondary">inactive</Badge>}
            </TableCell>
            <TableCell className="text-sm text-muted-foreground">{formatDate(b.created_at)}</TableCell>
          </TableRow>
        ))}
        {backends?.length === 0 && (
          <TableRow>
            <TableCell colSpan={4} className="py-8 text-center text-muted-foreground">
              No backends configured. Set SNAKEDISPATCH_BACKENDS on the server.
            </TableCell>
          </TableRow>
        )}
      </TableBody>
    </Table>
  )
}

export default function AdminPage() {
  const { resource = "users" } = useParams()
  const navigate = useNavigate()
  const { canAdminister, mode } = useAuth()

  if (mode === "loading") return null
  if (!canAdminister) return <Denied>You do not have access to administration.</Denied>
  const active = (RESOURCES as readonly string[]).includes(resource) ? (resource as Resource) : "users"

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
          <Tabs value={active} onValueChange={(r) => navigate(`/admin/${r}`)}>
            <TabsList>
              {RESOURCES.map((r) => (
                <TabsTrigger key={r} value={r} className="capitalize">
                  {r}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          {active === "users" && (
            <div className="rounded-lg border bg-card">
              <UsersTab />
            </div>
          )}
          {active === "networks" && <NetworksTab />}
          {active === "runs" && <RunsTab />}
          {active === "backends" && (
            <div className="rounded-lg border bg-card">
              <BackendsTab />
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
