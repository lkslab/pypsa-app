import type { ComponentType, ReactNode } from "react"
import {
  keepPreviousData,
  useQuery,
  type QueryKey,
  type UseQueryOptions,
} from "@tanstack/react-query"
import { Loader2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from "@/components/ui/empty"
import {
  ColumnsMenu,
  FacetFilter,
  ListTable,
  Pager,
  SearchInput,
  type FacetOption,
  type ListColumn,
} from "@/components/list-controls"
import { useListState, useOffsetGuard, type ListState } from "@/components/use-list-state"

/**
 * The list surface every resource list shares. `ListShell` is the page chrome
 * (scroll container, max-width, header with its actions row). `ListPage` is the
 * whole list: URL state, the query, the offset guard, toolbar, table and footer.
 * A page declares its columns, query, row menu and empty copy, nothing else.
 */

export function ListShell({
  title,
  description,
  actions,
  children,
}: {
  title: ReactNode
  description?: string
  actions?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-48 flex-1">
            <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
            {description && <p className="text-sm text-muted-foreground">{description}</p>}
          </div>
          {actions && (
            <div className="flex flex-wrap items-center justify-start gap-2 md:justify-end">
              {actions}
            </div>
          )}
        </div>
        {children}
      </div>
    </div>
  )
}

/**
 * The pageSize every list surface pages at, pinned here since `ListBody`
 * owns the footer's `Pager` and no caller needs a different one.
 */
export const PAGE_SIZE = 25

function ListBody<N extends string>({
  list,
  setList,
  filtered,
  clearFilters,
  total,
  noun,
  searchPlaceholder,
  facets,
  trailing,
  children,
}: {
  list: ListState<N>
  setList: (patch: Partial<ListState<N>>) => void
  filtered: boolean
  clearFilters: () => void
  total: number
  /** Singular noun for the footer count, e.g. "network"; pluralized with a trailing "s". */
  noun: string
  /** Omit for a list with no free-text field to search, hiding the search box entirely. */
  searchPlaceholder?: string
  facets?: ReactNode
  trailing?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {searchPlaceholder && (
            <SearchInput
              className="w-56"
              inputClassName="h-8"
              placeholder={searchPlaceholder}
              value={list.search}
              onChange={(v) => setList({ search: v, offset: 0 } as Partial<ListState<N>>)}
            />
          )}
          {facets}
          {filtered && (
            <Button variant="ghost" size="sm" onClick={clearFilters}>
              <X />
              Reset
            </Button>
          )}
          {trailing}
        </div>
      </div>

      {children}

      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span>
          {total} {noun}
          {total === 1 ? "" : "s"}
        </span>
        <Pager
          offset={list.offset}
          pageSize={PAGE_SIZE}
          total={total}
          onOffset={(o) => setList({ offset: o } as Partial<ListState<N>>)}
        />
      </div>
    </div>
  )
}

export type ListParams = {
  offset: number
  limit: number
  sort_by: string
  sort_dir: "asc" | "desc"
  filter_q?: string
}

export type ListResult<T> = { data: T[]; meta: { total: number } }

export type FacetDef<N extends string> = {
  name: N
  title: string
  icon?: ComponentType<{ className?: string }>
  options: FacetOption[]
}

/**
 * A resource list declared rather than wired. Read failures throw to the surrounding boundary.
 */
export function ListPage<T, R extends ListResult<T>, N extends string, K extends QueryKey>({
  storageKey,
  query,
  columns,
  sort,
  facets,
  noun,
  searchPlaceholder,
  primary,
  rowKey,
  rowMenu,
  onRowClick,
  empty,
  filteredEmpty,
  toolbar,
}: {
  storageKey: string
  query: (params: ListParams) => UseQueryOptions<R, Error, R, K>
  columns: ListColumn<T>[]
  sort: { by: string; dir?: "asc" | "desc" }
  facets?: FacetDef<N>[]
  noun: string
  searchPlaceholder?: string
  primary: { header: string; sortField: string; hint?: string; cell: (row: T) => ReactNode }
  rowKey: (row: T) => string
  rowMenu?: (row: T) => ReactNode
  onRowClick?: (row: T) => void
  empty: { title: string; description?: string; action?: ReactNode }
  filteredEmpty: string
  toolbar?: ReactNode
}) {
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } =
    useListState<N, ListColumn<T>>(storageKey, columns, {
      sortBy: sort.by,
      sortDir: sort.dir,
      pageSize: PAGE_SIZE,
      facets: (facets ?? []).map((f) => f.name),
    })
  const { data, isPending, isFetching } = useQuery({
    ...query(params),
    placeholderData: keepPreviousData,
  })

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isPending, setList as (patch: { offset: number }) => void)

  return (
    <ListBody
      list={list}
      setList={setList}
      filtered={filtered}
      clearFilters={clearFilters}
      total={total}
      noun={noun}
      searchPlaceholder={searchPlaceholder}
      facets={facets?.map((f) => (
        <FacetFilter
          key={f.name}
          title={f.title}
          icon={f.icon}
          options={f.options}
          selected={list[f.name]}
          onChange={(v) => setList({ [f.name]: v, offset: 0 } as Partial<ListState<N>>)}
        />
      ))}
      trailing={
        <>
          {isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
          <ColumnsMenu
            columns={columns}
            hidden={list.hiddenCols}
            onChange={(v) => setList({ hiddenCols: v } as Partial<ListState<N>>)}
          />
          {toolbar}
        </>
      }
    >
      <ListTable
        columns={visibleColumns}
        rows={data?.data}
        isLoading={isPending}
        primaryHeader={primary.header}
        primaryHint={primary.hint}
        primarySortField={primary.sortField}
        sortBy={list.sortBy}
        sortDir={list.sortDir}
        onSort={toggleSort}
        rowKey={rowKey}
        renderPrimaryCell={primary.cell}
        rowMenu={rowMenu}
        onRowClick={onRowClick}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyTitle>{empty.title}</EmptyTitle>
              {empty.description && <EmptyDescription>{empty.description}</EmptyDescription>}
            </EmptyHeader>
            {empty.action && <EmptyContent>{empty.action}</EmptyContent>}
          </Empty>
        }
        filteredEmpty={
          filtered ? (
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyTitle>{filteredEmpty}</EmptyTitle>
              </EmptyHeader>
              <EmptyContent>
                <Button variant="outline" size="sm" onClick={clearFilters}>
                  Clear filters
                </Button>
              </EmptyContent>
            </Empty>
          ) : undefined
        }
      />
    </ListBody>
  )
}
