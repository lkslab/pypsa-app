import { Fragment, type ComponentType, type ReactNode } from "react"
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Columns3, RefreshCw, Search } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Pagination, PaginationContent, PaginationItem } from "@/components/ui/pagination"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { IconButton } from "@/components/icon-button"
import { SkeletonRows } from "@/components/skeletons"
import { errorMessage } from "@/lib/api/client"
import { cn } from "@/lib/utils"

/**
 * The pieces every list surface needs: search, facet filters, column visibility,
 * sortable headers, paging. Callers own debounce, sort-cycle semantics and
 * density (via className) — these only own the markup.
 */

type Density = "xs" | "sm"

export interface FacetOption {
  value: string
  label: string
}

export interface ColumnOption {
  value: string
  label: ReactNode
  /** Renders a labelled separator whenever it changes between neighbours. */
  group?: string
}

/**
 * One entry per optional column, driving the header, the cells and the
 * empty-row colSpan alike. The primary column and the row menu are not here —
 * they always show, so ListTable takes them separately.
 */
export interface ListColumn<T> {
  value: string
  label: string
  /** Tooltip on the header, for labels a reader cannot decode from the word alone. */
  hint?: string
  /** Responsive visibility, applied to header and cells together. */
  className?: string
  cellClassName?: string
  /** API field, when the header sorts. */
  sortField?: string
  cell: (row: T) => ReactNode
}

export function SearchInput({
  value,
  onChange,
  placeholder,
  className,
  inputClassName,
  autoFocus,
  "aria-label": ariaLabel,
}: {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  className?: string
  inputClassName?: string
  autoFocus?: boolean
  "aria-label"?: string
}) {
  return (
    <div className={cn("relative", className)}>
      <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
      <Input
        className={cn("pl-8", inputClassName)}
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        autoFocus={autoFocus}
        aria-label={ariaLabel ?? placeholder}
      />
    </div>
  )
}

/**
 * One dropdown per facet, so the options are one click away instead of buried
 * behind a generic filter label. `labelClassName` lets narrow panels drop the text
 * and keep the icon plus count badge.
 */
export function FacetFilter({
  title,
  icon: Icon,
  options,
  selected,
  onChange,
  size = "sm",
  className,
  labelClassName,
}: {
  title: string
  icon?: ComponentType<{ className?: string }>
  options: FacetOption[]
  selected: string[]
  onChange: (values: string[]) => void
  size?: Density
  className?: string
  labelClassName?: string
}) {
  if (!options.length) return null

  const toggle = (value: string) =>
    onChange(selected.includes(value) ? selected.filter((v) => v !== value) : [...selected, value])

  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="outline" size={size} className={className} />}>
        {Icon && <Icon />}
        <span className={labelClassName}>{title}</span>
        {selected.length > 0 && (
          <Badge className="h-4 min-w-4 px-1 text-2xs tabular-nums">{selected.length}</Badge>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {options.map((o) => (
          <DropdownMenuCheckboxItem
            key={o.value}
            checked={selected.includes(o.value)}
            onCheckedChange={() => toggle(o.value)}
            closeOnClick={false}
          >
            {o.label}
          </DropdownMenuCheckboxItem>
        ))}
        {selected.length > 0 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => onChange([])}>Clear filter</DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function ColumnsMenu({
  columns,
  hidden,
  onChange,
  size = "sm",
  className,
  label = "Columns",
  labelClassName,
}: {
  columns: ColumnOption[]
  hidden: string[]
  onChange: (hidden: string[]) => void
  size?: Density
  className?: string
  /** The trigger text, "Attributes" where the columns are PyPSA attributes. */
  label?: string
  labelClassName?: string
}) {
  if (!columns.length) return null

  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="outline" size={size} className={className} />}>
        <Columns3 />
        <span className={labelClassName}>{label}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {columns.map((c, i) => (
          <Fragment key={c.value}>
            {c.group && c.group !== columns[i - 1]?.group && (
              <>
                {i > 0 && <DropdownMenuSeparator />}
                {/* GroupLabel must sit inside a Group or Base UI throws (error #31). */}
                <DropdownMenuGroup>
                  <DropdownMenuLabel className="text-xs">{c.group}</DropdownMenuLabel>
                </DropdownMenuGroup>
              </>
            )}
            <DropdownMenuCheckboxItem
              checked={!hidden.includes(c.value)}
              onCheckedChange={(checked) =>
                onChange(checked ? hidden.filter((h) => h !== c.value) : [...hidden, c.value])
              }
              closeOnClick={false}
            >
              {c.label}
            </DropdownMenuCheckboxItem>
          </Fragment>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Header cell button. The caller owns the cycle — two-state here, three-state in tables. */
export function SortButton({
  field,
  sortBy,
  sortDir,
  onSort,
  className,
  children,
}: {
  field: string
  sortBy: string
  sortDir: "asc" | "desc"
  onSort: (field: string) => void
  className?: string
  children: ReactNode
}) {
  return (
    <button className={cn("flex items-center gap-1", className)} onClick={() => onSort(field)}>
      {children}
      {sortBy === field &&
        (sortDir === "asc" ? <ArrowUp className="size-3" /> : <ArrowDown className="size-3" />)}
    </button>
  )
}

/** Wraps a header label in a tooltip when the word alone does not carry it. */
function HeaderHint({ hint, children }: { hint?: string; children: ReactNode }): ReactNode {
  if (!hint) return children
  return (
    <Tooltip>
      <TooltipTrigger render={<span className="underline decoration-dotted underline-offset-4" />}>
        {children}
      </TooltipTrigger>
      <TooltipContent>{hint}</TooltipContent>
    </Tooltip>
  )
}

// A pinned cell paints over its neighbours, so it carries its own opaque
// background, plus the row hover tint the row can no longer show through it.
export const PINNED_CELL =
  "sticky left-0 z-10 bg-card group-hover/row:bg-row-hover"

/**
 * The table shell every list surface draws: sortable header, loading skeletons,
 * one error row, one empty state, then the rows. The caller owns what a row
 * means — its primary cell, its menu and what a click does.
 */
export function ListTable<T>({
  columns,
  rows,
  isLoading,
  error,
  errorLabel,
  onRetry,
  primaryHeader,
  primaryHint,
  primarySortField,
  sortBy,
  sortDir,
  onSort,
  rowKey,
  renderPrimaryCell,
  rowMenu,
  onRowClick,
  empty,
  filteredEmpty,
}: {
  columns: ListColumn<T>[]
  rows: T[] | undefined
  isLoading: boolean
  error: unknown
  /** Plural noun for the error row, e.g. "networks". */
  errorLabel: string
  /** Refetch, offered in the error row. */
  onRetry?: () => void
  primaryHeader: string
  /** Tooltip on the primary header, same purpose as `ListColumn.hint`. */
  primaryHint?: string
  primarySortField: string
  sortBy: string
  sortDir: "asc" | "desc"
  onSort: (field: string) => void
  rowKey: (row: T) => string
  renderPrimaryCell: (row: T) => ReactNode
  rowMenu: (row: T) => ReactNode
  onRowClick?: (row: T) => void
  empty: ReactNode
  /** Shown instead of `empty` when filters are what emptied the list. */
  filteredEmpty?: ReactNode
}) {
  // Primary column + the optional ones + the row-menu column.
  const span = columns.length + 2

  return (
    <Card className="gap-0 py-0">
      <Table>
        <TableHeader>
          <TableRow className="group/row">
            <TableHead className={cn("px-4 py-3", PINNED_CELL)}>
              <HeaderHint hint={primaryHint}>
                <SortButton field={primarySortField} sortBy={sortBy} sortDir={sortDir} onSort={onSort}>
                  {primaryHeader}
                </SortButton>
              </HeaderHint>
            </TableHead>
            {columns.map((col) => (
              <TableHead key={col.value} className={cn("px-4 py-3", col.className)}>
                <HeaderHint hint={col.hint}>
                  {col.sortField ? (
                    <SortButton field={col.sortField} sortBy={sortBy} sortDir={sortDir} onSort={onSort}>
                      {col.label}
                    </SortButton>
                  ) : (
                    col.label
                  )}
                </HeaderHint>
              </TableHead>
            ))}
            <TableHead className="w-10 px-4 py-3" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {isLoading && <SkeletonRows rows={5} columns={span} />}
          {!!error && (
            <TableRow className="hover:bg-transparent">
              <TableCell colSpan={span} className="px-4 py-12 text-center">
                <p className="text-destructive">
                  Could not load {errorLabel}: {errorMessage(error)}
                </p>
                {onRetry && (
                  <Button variant="outline" size="sm" className="mt-3" onClick={onRetry}>
                    <RefreshCw className="size-3.5" />
                    Try again
                  </Button>
                )}
              </TableCell>
            </TableRow>
          )}
          {!isLoading && !error && rows?.length === 0 && (
            <TableRow className="hover:bg-transparent">
              <TableCell colSpan={span} className="px-4 py-12">
                {filteredEmpty ?? empty}
              </TableCell>
            </TableRow>
          )}
          {rows?.map((row) => (
            <TableRow
              key={rowKey(row)}
              className={cn("group/row", onRowClick && "cursor-pointer")}
              // Opening a row was mouse-only; the row menu never carried "open".
              tabIndex={onRowClick ? 0 : undefined}
              role={onRowClick ? "button" : undefined}
              onClick={onRowClick && (() => onRowClick(row))}
              onKeyDown={
                onRowClick &&
                ((e) => {
                  if (e.target !== e.currentTarget) return
                  if (e.key !== "Enter" && e.key !== " ") return
                  e.preventDefault()
                  onRowClick(row)
                })
              }
            >
              <TableCell className={cn("px-4 py-3", PINNED_CELL)}>{renderPrimaryCell(row)}</TableCell>
              {columns.map((col) => (
                <TableCell key={col.value} className={cn("px-4 py-3", col.className, col.cellClassName)}>
                  {col.cell(row)}
                </TableCell>
              ))}
              <TableCell
                className="w-10 shrink-0 whitespace-nowrap px-4 py-2"
                onClick={(e) => e.stopPropagation()}
              >
                {rowMenu(row)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Card>
  )
}

export function Pager({
  offset,
  pageSize,
  total,
  onOffset,
  className,
}: {
  offset: number
  pageSize: number
  total: number
  onOffset: (offset: number) => void
  className?: string
}) {
  const page = Math.floor(offset / pageSize) + 1
  const pages = Math.max(1, Math.ceil(total / pageSize))

  // Native buttons keep the disabled affordance the Pagination links (anchors) cannot carry.
  return (
    <Pagination className={cn("mx-0 w-auto justify-start", className)}>
      <PaginationContent className="gap-2">
        <PaginationItem>
          <IconButton
            label="Previous page"
            variant="outline"
            size="icon-xs"
            disabled={offset === 0}
            onClick={() => onOffset(Math.max(0, offset - pageSize))}
          >
            <ChevronLeft />
          </IconButton>
        </PaginationItem>
        <PaginationItem className="whitespace-nowrap px-1 text-xs tabular-nums text-muted-foreground">
          {page} / {pages}
        </PaginationItem>
        <PaginationItem>
          <IconButton
            label="Next page"
            variant="outline"
            size="icon-xs"
            disabled={offset + pageSize >= total}
            onClick={() => onOffset(offset + pageSize)}
          >
            <ChevronRight />
          </IconButton>
        </PaginationItem>
      </PaginationContent>
    </Pagination>
  )
}
