import { Globe, Loader2 } from "lucide-react"
import { useNavigate } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { ListTable, type ListColumn } from "@/components/list-controls"
import { ListBody, PAGE_SIZE } from "@/components/list-page"
import { DateTime } from "@/components/date-time"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import type { AdminProjectResponse } from "@/lib/api/client"
import { useAdminProjects } from "@/lib/api/queries"

const contentsLabel = (p: AdminProjectResponse) =>
  `${p.network_count} networks · ${p.run_count} runs · ${p.report_count} reports · ${p.session_count} chats`

const PROJECT_COLUMNS: ListColumn<AdminProjectResponse>[] = [
  {
    value: "owners",
    label: "Owners",
    className: "hidden md:table-cell",
    cellClassName: "text-sm",
    cell: (p) => p.owners.map((o) => o.username).join(", "),
  },
  {
    value: "members",
    label: "Members",
    className: "hidden md:table-cell",
    cellClassName: "text-sm",
    cell: (p) => p.member_count,
  },
  {
    value: "contents",
    label: "Contents",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (p) => contentsLabel(p),
  },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (p) => <DateTime value={p.created_at} />,
  },
]

export function ProjectsTab() {
  const navigate = useNavigate()
  const { list, setList, params, toggleSort, filtered, clearFilters } = useListState(
    "admin:projects",
    PROJECT_COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: [] },
  )
  const { sortBy, sortDir } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminProjects(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isLoading, setList)

  return (
    <ListBody
      list={list}
      setList={setList}
      filtered={filtered}
      clearFilters={clearFilters}
      total={total}
      noun="project"
      searchPlaceholder="Search projects…"
      trailing={isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
    >
      <ListTable
        columns={PROJECT_COLUMNS}
        rows={data?.data}
        isLoading={isLoading}
        error={error}
        errorLabel="projects"
        onRetry={() => void refetch()}
        primaryHeader="Name"
        primarySortField="name"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(p) => p.id}
        onRowClick={(p) => navigate(`/projects/${p.id}`)}
        rowMenu={() => null}
        renderPrimaryCell={(p) => (
          <div className="flex items-center gap-2">
            {p.instance_visible && (
              <Globe
                className="size-3.5 shrink-0 text-muted-foreground"
                aria-label="Visible to everyone on this instance"
              />
            )}
            <span className="truncate font-medium">{p.name}</span>
            {p.is_personal && <Badge variant="outline">Personal</Badge>}
          </div>
        )}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyDescription>No projects on this server.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
        filteredEmpty={
          filtered ? (
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyDescription>No projects match this filter.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : undefined
        }
      />
    </ListBody>
  )
}
