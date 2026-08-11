import { useEffect, useMemo } from "react"
import { buildFilterQ } from "@/lib/api/queries"
import { useDebounced } from "@/lib/use-debounced"
import { useTabState } from "./tab-context"

interface BaseListState {
  search: string
  offset: number
  sortBy: string
  sortDir: "asc" | "desc"
  hiddenCols: string[]
}

/** Base state plus one string[] slot per facet the caller declared. */
export type ListState<N extends string> = BaseListState & Record<N, string[]>

/** What useTabState sees. The precise per-facet type is applied on the way out. */
type LooseListState = BaseListState & Record<string, unknown>

const blankFacets = (names: readonly string[]) => Object.fromEntries(names.map((n) => [n, []]))

/**
 * The state every list surface keeps: search, paging, sort, facet filters and
 * column visibility. Held per tab, so two tabs on the same list sort and page
 * independently. Facet names are the caller's — each becomes both a stored key
 * and the filter field sent to the API.
 */
export function useListState<N extends string, C extends { value: string }>(
  slot: string,
  columns: readonly C[],
  defaults: { sortBy: string; sortDir?: "asc" | "desc"; pageSize: number; facets: readonly N[] },
) {
  const { pageSize, facets: facetNames } = defaults
  // Facet names are fixed per call site, so a joined key is a stable dep.
  const facetKey = facetNames.join(",")

  const [raw, setRaw] = useTabState<LooseListState>(slot, {
    search: "",
    offset: 0,
    sortBy: defaults.sortBy,
    sortDir: defaults.sortDir ?? "desc",
    hiddenCols: [],
    ...blankFacets(facetNames),
  })
  const list = raw as ListState<N>
  const { search, offset, sortBy, sortDir, hiddenCols } = list
  const debouncedSearch = useDebounced(search, 300)

  const facets = useMemo(
    () => Object.fromEntries(facetKey.split(",").map((n) => [n, raw[n] as string[]])),
    [raw, facetKey],
  )

  const visibleColumns = useMemo(() => {
    const hidden = new Set(hiddenCols)
    return columns.filter((c) => !hidden.has(c.value))
  }, [columns, hiddenCols])

  const params = useMemo(
    () => ({
      offset,
      limit: pageSize,
      sort_by: sortBy,
      sort_dir: sortDir,
      filter_q: buildFilterQ(debouncedSearch, facets),
    }),
    [offset, pageSize, sortBy, sortDir, debouncedSearch, facets],
  )

  /** Two-state cycle: re-clicking the sorted column flips it, a new column starts ascending. */
  const toggleSort = (field: string) => {
    if (sortBy === field) setRaw({ sortDir: sortDir === "asc" ? "desc" : "asc", offset: 0 })
    else setRaw({ sortBy: field, sortDir: "asc", offset: 0 })
  }

  const filtered = !!search || facetNames.some((n) => list[n].length > 0)
  const clearFilters = () => setRaw({ search: "", offset: 0, ...blankFacets(facetNames) })

  return {
    list,
    setList: setRaw as (patch: Partial<ListState<N>>) => void,
    params,
    visibleColumns,
    toggleSort,
    filtered,
    clearFilters,
  }
}

/** A persisted offset can outlive the result set it was paged into. */
export function useOffsetGuard(
  offset: number,
  total: number,
  isLoading: boolean,
  setList: (patch: { offset: number }) => void,
) {
  useEffect(() => {
    if (!isLoading && total > 0 && offset >= total) setList({ offset: 0 })
  }, [isLoading, total, offset, setList])
}
