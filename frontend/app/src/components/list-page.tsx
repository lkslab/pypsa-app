import type { ReactNode } from "react"
import { X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Pager, SearchInput } from "@/components/list-controls"
import type { ListState } from "@/components/use-list-state"

/**
 * The two-layer scaffold every list surface shares: `ListShell` is the page
 * chrome (scroll container, max-width, header with its actions row);
 * `ListBody` is the toolbar-table-footer wiring around a table the caller
 * still owns. Both take slots rather than booleans, so a caller adds a
 * facet, a header button or a trailing action without either component
 * knowing what it renders.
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
          {actions && <div className="flex flex-wrap items-center justify-end gap-2">{actions}</div>}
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

export function ListBody<N extends string>({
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
