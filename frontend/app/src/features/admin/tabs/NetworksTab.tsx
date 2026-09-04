import { Loader2, Trash2, User } from "lucide-react"
import { useNavigate } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { FacetFilter, ListTable, type ListColumn } from "@/components/list-controls"
import { ListBody } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { formatBytes, humanize } from "@/lib/format"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import type { NetworkResponse } from "@/lib/api/client"
import { useAdminNetworks } from "@/lib/api/queries"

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

export function NetworksTab() {
  const navigate = useNavigate()
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "admin:networks",
    NETWORK_COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["owner"] },
  )
  const { owner, sortBy, sortDir } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminNetworks(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isLoading, setList)
  const ownerOptions = (data?.meta.owners ?? []).map((u) => ({ value: u.username, label: u.username }))

  return (
    <ListBody
      list={list}
      setList={setList}
      filtered={filtered}
      clearFilters={clearFilters}
      total={total}
      noun="network"
      searchPlaceholder="Search networks…"
      facets={
        <FacetFilter
          title="Owner"
          icon={User}
          options={ownerOptions}
          selected={owner}
          onChange={(v) => setList({ owner: v, offset: 0 })}
        />
      }
      trailing={isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
    >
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
    </ListBody>
  )
}
