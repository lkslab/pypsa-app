import { useCallback, useMemo } from "react"
import { Info } from "lucide-react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Toolbar } from "@/workspace"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import {
  TableBody,
  TableCell,
  TableComponent,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { ErrorState } from "@/components/list-rows"
import { TableSkeleton } from "@/components/skeletons"
import { ColumnsMenu, Pager, PINNED_CELL, SearchInput, SortButton } from "@/components/list-controls"
import { ComponentValue } from "@/components/ComponentValue"
import { useNetworkDetail, useComponentData } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { componentCounts, getComponentSpec, groupFields, orderComponents } from "@/lib/registry/components"
import { useDebounced } from "@/lib/use-debounced"
import { useOffsetGuard } from "@/components/use-list-state"
import { cn } from "@/lib/utils"
import { useScratch, useTabEntry } from "@/workspace"
import { useSelectRow, useRowSelection } from "./row-selection"

const PAGE_SIZE = 100

interface TableState {
  search: string
  offset: number
  sortBy: string
  sortDir: "asc" | "desc"
  hiddenCols: string[]
}

const TABLE_DEFAULTS: TableState = { search: "", offset: 0, sortBy: "", sortDir: "asc", hiddenCols: [] }

export default function TablesView({ projectId, path }: { projectId: string; path: string }) {
  const { entry } = useTabEntry()
  const { data: network } = useNetworkDetail(projectId, path)
  const { colorFor } = useCarrierColors(projectId, path)
  const selection = useRowSelection()
  const select = useSelectRow()

  const counts = componentCounts(network?.components_count) ?? {}
  const available = orderComponents(Object.keys(counts).filter((k) => counts[k] > 0))
  const component = entry.state.fields.component || available[0]

  // Sort, search and hidden columns are kept per component, so switching component never sends the previous one's sort column to the API.
  const [slot, patchSlot] = useScratch("tables", {} as Record<string, Partial<TableState>>)
  // A template string, not `component ?? ""`: the compiler lint cannot prove the latter stable for the callback below.
  const key = `${component ?? ""}`
  const table: TableState = { ...TABLE_DEFAULTS, ...slot[key] }
  // The updater merges against the slot at call time, so the callback stays stable across renders.
  const setTable = useCallback(
    (patch: Partial<TableState>) => patchSlot((cur) => ({ ...cur, [key]: { ...cur[key], ...patch } })),
    [key, patchSlot],
  )
  const { search, offset, sortBy, sortDir } = table
  const debouncedSearch = useDebounced(search, 300)
  const hiddenCols = useMemo(() => new Set(table.hiddenCols), [table.hiddenCols])

  const { data, isLoading, isFetching, isPlaceholderData, error, refetch } = useComponentData(projectId, path, component, {
    offset,
    limit: PAGE_SIZE,
    // The name column's SortButton uses `index` as its field key since it renders
    // the record's index labeled `name`, but the backend's real column is `name`.
    sort_by: sortBy === "index" ? "name" : sortBy || undefined,
    sort_dir: sortDir,
    search: debouncedSearch || undefined,
  })

  const spec = component ? getComponentSpec(component) : null

  const columnGroups = useMemo(
    () => (data && spec ? groupFields(spec, data.columns) : []),
    [data, spec],
  )

  const columnGroupOf = useMemo(() => {
    const map = new Map<string, string>()
    for (const [group, fields] of columnGroups) for (const field of fields) map.set(field, group)
    return map
  }, [columnGroups])

  const columnOptions = useMemo(
    () =>
      columnGroups.flatMap(([group, fields]) =>
        fields.map((f) => ({ value: f, label: <span className="font-mono text-xs">{f}</span>, group })),
      ),
    [columnGroups],
  )

  // [name, index] pairs so the cell loop does not indexOf() per cell.
  const visibleColumns = useMemo(
    () =>
      data?.columns.flatMap((c, i) => (hiddenCols.has(c) ? [] : [[c, i] as const])) ?? [],
    [data, hiddenCols],
  )

  const toggleSort = (col: string) => {
    if (sortBy !== col) setTable({ sortBy: col, sortDir: "asc", offset: 0 })
    else if (sortDir === "asc") setTable({ sortDir: "desc", offset: 0 })
    else setTable({ sortBy: "", sortDir: "asc", offset: 0 })
  }

  const total = data?.total ?? 0
  // The offset is persisted per component, so it can outlive the rows it paged into.
  useOffsetGuard(offset, total, isLoading, setTable)

  if (!component) {
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>No components.</EmptyTitle>
        </EmptyHeader>
      </Empty>
    )
  }

  return (
    <div className="flex h-full flex-col">
      <Toolbar
        end={
          <>
            <ColumnsMenu
              label="Attributes"
              columns={columnOptions}
              hidden={table.hiddenCols}
              onChange={(v) => setTable({ hiddenCols: v })}
            />
            <span className="whitespace-nowrap">{total} rows</span>
            <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setTable({ offset: o })} />
          </>
        }
      >
        <Select
          value={component}
          onValueChange={(name) => name && select(name, null)}
          // Without items the trigger shows the raw value instead of the label.
          items={available.map((name) => ({
            value: name,
            label: `${getComponentSpec(name).label} (${counts[name]})`,
          }))}
        >
          <SelectTrigger className="w-44" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {available.map((name) => (
              <SelectItem key={name} value={name}>
                {getComponentSpec(name).label} ({counts[name]})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <SearchInput
          className="w-56"
          inputClassName="h-8"
          placeholder="Search…"
          value={search}
          onChange={(v) => setTable({ search: v, offset: 0 })}
        />
        {isFetching && <Spinner className="h-auto" />}
      </Toolbar>

      {network?.rename_note && (
        <div className="shrink-0 px-3 py-2">
          <Alert>
            <Info />
            <AlertDescription>{network.rename_note}</AlertDescription>
          </Alert>
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-auto">
        {isLoading ? (
          <TableSkeleton rows={8} columns={6} />
        ) : error ? (
          <div className="p-6">
            <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
          </div>
        ) : (
          <TableComponent className="tabular-nums">
            <TableHeader className="sticky top-0 z-20 bg-card shadow-header-rule">
              <TableRow className="group/row">
                <TableHead className={cn(PINNED_CELL, "z-30")}>
                  <SortButton field="index" sortBy={sortBy} sortDir={sortDir} onSort={toggleSort}>
                    name
                  </SortButton>
                </TableHead>
                {visibleColumns.map(([col]) => (
                  <TableHead key={col}>
                    <Tooltip>
                      <TooltipTrigger render={<span className="inline-flex" />}>
                        <SortButton
                          field={col}
                          sortBy={sortBy}
                          sortDir={sortDir}
                          onSort={toggleSort}
                          className="font-mono text-xs"
                        >
                          {col}
                        </SortButton>
                      </TooltipTrigger>
                      <TooltipContent>
                        {columnGroupOf.get(col)} · {data?.dtypes[col]}
                      </TooltipContent>
                    </Tooltip>
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {data?.index.map((rowId, i) => {
                const selected = selection?.component === component && selection.id === rowId
                const activate = () => !isPlaceholderData && select(component, rowId)
                return (
                  <TableRow
                    key={rowId}
                    role="button"
                    tabIndex={0}
                    aria-current={selected ? "true" : undefined}
                    // Skips selection while isPlaceholderData is true, since keepPreviousData can
                    // still be showing the previous component's rows under the new component.
                    onClick={activate}
                    onKeyDown={(e) => {
                      if (e.target !== e.currentTarget) return
                      if (e.key !== "Enter" && e.key !== " ") return
                      e.preventDefault()
                      activate()
                    }}
                    className={cn("group/row cursor-pointer", selected && "bg-accent")}
                  >
                    <TableCell
                      className={cn(
                        PINNED_CELL,
                        "bg-background font-medium group-hover/row:bg-row-hover-canvas",
                        selected && "bg-accent group-hover/row:bg-accent",
                      )}
                    >
                      {rowId}
                    </TableCell>
                    {visibleColumns.map(([col, ci]) => (
                      <TableCell key={col}>
                        <ComponentValue
                          value={data.data[i][ci]}
                          dtype={data.dtypes[col]}
                          column={col}
                          colorFor={colorFor}
                        />
                      </TableCell>
                    ))}
                  </TableRow>
                )
              })}
              {data && data.index.length === 0 && (
                <TableRow className="hover:bg-transparent">
                  <TableCell colSpan={visibleColumns.length + 1} className="py-10">
                    <Empty className="border-0 py-0">
                      <EmptyTitle>No rows match.</EmptyTitle>
                    </Empty>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </TableComponent>
        )}
      </div>
    </div>
  )
}
