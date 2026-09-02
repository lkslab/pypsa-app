import { useMemo } from "react"
import { Loader2 } from "lucide-react"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { ErrorState } from "@/components/list-rows"
import { TableSkeleton } from "@/components/skeletons"
import { ColumnsMenu, Pager, SearchInput, SortButton } from "@/components/list-controls"
import { ComponentValue } from "@/components/ComponentValue"
import { useNetwork, useComponentData } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { componentCounts, getComponentSpec, groupFields, orderComponents } from "@/lib/registry/components"
import { useDebounced } from "@/lib/use-debounced"
import { useOffsetGuard } from "@/stores/use-list-state"
import { cn } from "@/lib/utils"
import { useTabEntry, useTabState } from "@/stores/tab-context"
import { useSelect, useSelection } from "@/stores/workspace"

const PAGE_SIZE = 100

export default function TablesView({ networkId }: { networkId: string }) {
  const { entry } = useTabEntry()
  const { data: network } = useNetwork(networkId)
  const { colorFor } = useCarrierColors(networkId)
  const selection = useSelection()
  const select = useSelect()

  const counts = componentCounts(network?.components_count) ?? {}
  const available = orderComponents(Object.keys(counts).filter((k) => counts[k] > 0))
  const stored = entry.state.component
  const component = (typeof stored === "string" && stored) || available[0]

  // Sort, search and hidden columns are per component — a slot each, so switching
  // component never sends the previous one's sort column to the API, however the
  // switch was made (toolbar, outline, deep link).
  const [table, setTable] = useTabState(`tables:${component ?? ""}`, {
    search: "",
    offset: 0,
    sortBy: "",
    sortDir: "asc" as "asc" | "desc",
    hiddenCols: [] as string[],
  })
  const { search, offset, sortBy, sortDir } = table
  const debouncedSearch = useDebounced(search, 300)
  const hiddenCols = useMemo(() => new Set(table.hiddenCols), [table.hiddenCols])

  const { data, isLoading, isFetching, isPlaceholderData, error, refetch } = useComponentData(networkId, component, {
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
      <div className="flex shrink-0 items-center gap-2 border-b bg-background px-3 py-2">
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
        {isFetching && <Loader2 className="size-4 animate-spin text-muted-foreground" />}
        <div className="ml-auto flex items-center gap-2">
          <ColumnsMenu
            columns={columnOptions}
            hidden={table.hiddenCols}
            onChange={(v) => setTable({ hiddenCols: v })}
          />
          <span className="text-xs text-muted-foreground">{total} rows</span>
          <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setTable({ offset: o })} />
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto">
        {isLoading ? (
          <TableSkeleton rows={8} columns={6} />
        ) : error ? (
          <div className="p-6">
            <ErrorState error={error} onRetry={() => void refetch()} className="rounded-lg border p-6" />
          </div>
        ) : (
          <table className="w-full border-collapse text-sm">
            <thead className="sticky top-0 z-10 bg-card shadow-[0_1px_0_0_var(--border)]">
              <tr>
                <th className="whitespace-nowrap px-3 py-1.5 text-left font-medium">
                  <SortButton field="index" sortBy={sortBy} sortDir={sortDir} onSort={toggleSort}>
                    name
                  </SortButton>
                </th>
                {visibleColumns.map(([col]) => (
                  <th key={col} className="whitespace-nowrap px-3 py-1.5 text-left font-medium">
                    <SortButton
                      field={col}
                      sortBy={sortBy}
                      sortDir={sortDir}
                      onSort={toggleSort}
                      className="font-mono text-xs"
                    >
                      {col}
                    </SortButton>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data?.index.map((rowId, i) => (
                <tr
                  key={rowId}
                  // While the rows are the previous component's, a click would pair
                  // this component with a row id that belongs to that one.
                  // guard only — scoping keepPreviousData to paging is
                  // the real fix, which the per-component query key cannot express.
                  onClick={() => !isPlaceholderData && select(component, rowId)}
                  className={cn(
                    "cursor-pointer border-b border-border/50 hover:bg-list-item-hover",
                    selection?.component === component && selection.id === rowId && "bg-accent",
                  )}
                >
                  <td className="whitespace-nowrap px-3 py-1 font-medium">{rowId}</td>
                  {visibleColumns.map(([col, ci]) => (
                    <td key={col} className="whitespace-nowrap px-3 py-1">
                      <ComponentValue
                        value={data.data[i][ci]}
                        dtype={data.dtypes[col]}
                        column={col}
                        colorFor={colorFor}
                      />
                    </td>
                  ))}
                </tr>
              ))}
              {data && data.index.length === 0 && (
                <tr>
                  <td
                    colSpan={visibleColumns.length + 1}
                    className="px-3 py-10 text-center text-muted-foreground"
                  >
                    No rows match.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}
