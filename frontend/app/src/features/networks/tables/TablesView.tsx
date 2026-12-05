import { useCallback, useMemo, useState } from "react"
import { Info } from "lucide-react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Toolbar } from "@/workspace"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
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
import { TableSkeleton } from "@/components/skeletons"
import {
  ColumnsMenu,
  Pager,
  PINNED_CELL,
  SearchInput,
  SortButton,
} from "@/components/list-controls"
import { ComponentValue } from "@/components/ComponentValue"
import type { NetworkDetail } from "@/lib/api/types"
import { useNetworkDetail, useComponentData } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { componentCounts, getComponentSpec, groupFields } from "./components"
import { useDebounced } from "@/lib/use-debounced"
import { useOffsetGuard } from "@/components/use-list-state"
import { cn } from "@/lib/utils"
import { useScratch, useTabField } from "@/workspace"
import { useSelectRow, useRowSelection } from "./row-selection"
import { TABLE_DEFAULTS, type TableState } from "./scratch"

const PAGE_SIZE = 100

export default function TablesView({ projectId, path }: { projectId: string; path: string }) {
  const [picked] = useTabField("component")
  const [row] = useTabField("row")
  const { data: network } = useNetworkDetail(projectId, path)

  const counts = componentCounts(network?.components_count) ?? {}
  const available = Object.keys(counts).filter((k) => counts[k] > 0)
  const component = picked || available[0]

  if (!component) {
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>No components.</EmptyTitle>
        </EmptyHeader>
      </Empty>
    )
  }

  // Keyed by component so a switch remounts the table and reseeds its search.
  return (
    <ComponentTable
      key={component}
      projectId={projectId}
      path={path}
      component={component}
      available={available}
      counts={counts}
      network={network}
      searchSeed={row}
    />
  )
}

function ComponentTable({
  projectId,
  path,
  component,
  available,
  counts,
  network,
  searchSeed,
}: {
  projectId: string
  path: string
  component: string
  available: string[]
  counts: Record<string, number>
  network: NetworkDetail | undefined
  searchSeed: string
}) {
  const { colorFor } = useCarrierColors(projectId, path)
  const selection = useRowSelection()
  const select = useSelectRow()

  // Seeded once per mount so a later row click never clobbers what was typed.
  const [search, setSearch] = useState(searchSeed)
  // Per component, so a switch never sends the previous component's sort column to the API.
  const [slot, patchSlot] = useScratch("tables")
  const table: TableState = { ...TABLE_DEFAULTS, ...slot[component] }
  // The updater merges against the slot at call time, so the callback stays stable across renders.
  const setTable = useCallback(
    (patch: Partial<TableState>) =>
      patchSlot((cur) => ({ ...cur, [component]: { ...cur[component], ...patch } })),
    [component, patchSlot],
  )
  const { offset, sortBy, sortDir } = table
  const debouncedSearch = useDebounced(search, 300)
  const hiddenCols = useMemo(() => new Set(table.hiddenCols), [table.hiddenCols])

  const { data, isLoading, isFetching, isPlaceholderData } = useComponentData(
    projectId,
    path,
    component,
    {
      offset,
      limit: PAGE_SIZE,
      // The name column's SortButton uses `index` as its field key since it renders
      // the record's index labeled `name`, but the backend's real column is `name`.
      sort_by: sortBy === "index" ? "name" : sortBy || undefined,
      sort_dir: sortDir,
      search: debouncedSearch || undefined,
    },
  )

  const spec = getComponentSpec(component)

  const columnGroups = useMemo(() => (data ? groupFields(spec, data.columns) : []), [data, spec])

  const columnGroupOf = useMemo(() => {
    const map = new Map<string, string>()
    for (const [group, fields] of columnGroups) for (const field of fields) map.set(field, group)
    return map
  }, [columnGroups])

  const columnOptions = useMemo(
    () =>
      columnGroups.flatMap(([group, fields]) =>
        fields.map((f) => ({
          value: f,
          label: <span className="font-mono text-xs">{f}</span>,
          group,
        })),
      ),
    [columnGroups],
  )

  // [name, index] pairs so the cell loop does not indexOf() per cell.
  const visibleColumns = useMemo(
    () => data?.columns.flatMap((c, i) => (hiddenCols.has(c) ? [] : [[c, i] as const])) ?? [],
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

  return (
    <div className="isolate flex h-full flex-col">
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
            <Pager
              offset={offset}
              pageSize={PAGE_SIZE}
              total={total}
              onOffset={(o) => setTable({ offset: o })}
            />
          </>
        }
      >
        <Select
          value={component}
          onValueChange={(name) => name && select(name, null)}
          // Without items the trigger shows the raw value instead of the label.
          items={available.map((name) => ({
            value: name,
            label: `${name} (${counts[name]})`,
          }))}
        >
          <SelectTrigger className="w-44" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {available.map((name) => (
              <SelectItem key={name} value={name}>
                {name} ({counts[name]})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {data?.description && (
          <span className="truncate text-xs text-muted-foreground">{data.description}</span>
        )}
        <SearchInput
          className="w-56"
          inputClassName="h-8"
          placeholder="Search…"
          value={search}
          onChange={(v) => {
            setSearch(v)
            if (offset) setTable({ offset: 0 })
          }}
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
        ) : (
          <TableComponent className="tabular-nums">
            <TableHeader className="sticky top-0 z-sticky bg-card shadow-header-rule">
              <TableRow className="group/row">
                <TableHead className={cn(PINNED_CELL, "z-pinned")}>
                  <SortButton field="index" sortBy={sortBy} sortDir={sortDir} onSort={toggleSort}>
                    name
                  </SortButton>
                </TableHead>
                {visibleColumns.map(([col]) => {
                  const meta = data?.attributes?.[col]
                  const unit = meta?.unit
                  const hasDefault = meta?.default != null && meta.default !== ""
                  return (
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
                          {unit && (
                            <span className="ml-1 text-xs text-muted-foreground">{unit}</span>
                          )}
                        </TooltipTrigger>
                        <TooltipContent>
                          <div className="flex flex-col gap-1">
                            {meta?.description && <div>{meta.description}</div>}
                            <div className="whitespace-nowrap">
                              {columnGroupOf.get(col)} · {data?.dtypes[col]}
                            </div>
                            {hasDefault && <div>Default: {String(meta?.default)}</div>}
                          </div>
                        </TooltipContent>
                      </Tooltip>
                    </TableHead>
                  )
                })}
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
                    className={cn(
                      "group/row cursor-pointer focus-visible:-outline-offset-2",
                      selected && "bg-accent",
                    )}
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
