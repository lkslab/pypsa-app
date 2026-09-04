import { useCallback, useEffect, useMemo, useState } from "react"
import { useSearchParams } from "react-router"
import { buildFilterQ } from "@/lib/api/queries/shared"
import { useDebounced } from "@/lib/use-debounced"

interface BaseListState {
  search: string
  offset: number
  sortBy: string
  sortDir: "asc" | "desc"
  hiddenCols: string[]
}

/** Base state plus one string[] slot per facet the caller declared. */
export type ListState<N extends string> = BaseListState & Record<N, string[]>

const colsKey = (storageKey: string) => `pypsa-cols-${storageKey}`

const readHiddenCols = (storageKey: string): string[] => {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(colsKey(storageKey)) ?? "[]")
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : []
  } catch {
    return []
  }
}

/**
 * The state every list surface keeps: search, paging, sort and facet filters
 * live in the URL — a filtered, sorted page is a shareable address, and every
 * change is a replace so the back button walks pages rather than keystrokes.
 * Column visibility is a device preference and stays in localStorage. Facet
 * names are the caller's — each becomes a URL param and the filter field sent
 * to the API.
 */
export function useListState<N extends string, C extends { value: string }>(
  storageKey: string,
  columns: readonly C[],
  defaults: { sortBy: string; sortDir?: "asc" | "desc"; pageSize: number; facets: readonly N[] },
) {
  const { pageSize, facets: facetNames } = defaults
  const defaultDir = defaults.sortDir ?? "desc"
  const [searchParams, setSearchParams] = useSearchParams()
  const [hiddenCols, setHiddenCols] = useState(() => readHiddenCols(storageKey))

  const search = searchParams.get("q") ?? ""
  const offset = Math.max(0, Number.parseInt(searchParams.get("offset") ?? "", 10) || 0)
  const sortBy = searchParams.get("sort") ?? defaults.sortBy
  const dir = searchParams.get("dir")
  const sortDir: "asc" | "desc" = dir === "asc" || dir === "desc" ? dir : defaultDir
  const debouncedSearch = useDebounced(search, 300)

  // searchParams is a fresh object per navigation, so this memo keys off it.
  const facets = useMemo(
    () => Object.fromEntries(facetNames.map((n) => [n, searchParams.getAll(n)])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [searchParams, facetNames.join(",")],
  )

  const list = useMemo(
    () => ({ search, offset, sortBy, sortDir, hiddenCols, ...facets }) as ListState<N>,
    [search, offset, sortBy, sortDir, hiddenCols, facets],
  )

  const setList = useCallback(
    (patch: Partial<ListState<N>>) => {
      const { hiddenCols: cols, ...urlPatch } = patch
      if (cols) {
        setHiddenCols(cols)
        localStorage.setItem(colsKey(storageKey), JSON.stringify(cols))
      }
      if (Object.keys(urlPatch).length === 0) return
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          const write = (key: string, value: string, blank: string) => {
            if (value === blank) next.delete(key)
            else next.set(key, value)
          }
          for (const [key, value] of Object.entries(urlPatch)) {
            if (key === "search") write("q", value as string, "")
            else if (key === "offset") write("offset", String(value), "0")
            else if (key === "sortBy") write("sort", value as string, defaults.sortBy)
            else if (key === "sortDir") write("dir", value as string, defaultDir)
            else {
              next.delete(key)
              for (const v of value as string[]) next.append(key, v)
            }
          }
          return next
        },
        // Refining a list is not a page change, so it must not grow history.
        { replace: true },
      )
    },
    [setSearchParams, storageKey, defaults.sortBy, defaultDir],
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
    if (sortBy === field) setList({ sortDir: sortDir === "asc" ? "desc" : "asc", offset: 0 } as Partial<ListState<N>>)
    else setList({ sortBy: field, sortDir: "asc", offset: 0 } as Partial<ListState<N>>)
  }

  const filtered = !!search || facetNames.some((n) => (facets[n]?.length ?? 0) > 0)
  const clearFilters = () =>
    setList({
      search: "",
      offset: 0,
      ...Object.fromEntries(facetNames.map((n) => [n, []])),
    } as Partial<ListState<N>>)

  return { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters }
}

/** A shared or stale offset can outlive the result set it was paged into. */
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
