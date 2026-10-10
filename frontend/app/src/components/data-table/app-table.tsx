import type { ReactNode } from "react"
import {
  type ColumnDef,
  flexRender,
  type RowData,
  tableFeatures,
  useTable,
} from "@tanstack/react-table"
import {
  TableBody,
  TableCell,
  TableComponent,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { cn } from "@/lib/utils"

/** No features and no row-model slots: only the core row model is in play. */
const appTableFeatures = tableFeatures({})

/** Column definition for AppTable, fixed to its feature set. */
export type AppTableColumn<TData extends RowData> = ColumnDef<
  typeof appTableFeatures,
  TData,
  unknown
>

/** Click targets a row click must leave to the control under the pointer. */
const INTERACTIVE_TARGETS =
  "button, a, input, select, textarea, label, [role=button], [role=menuitem], [role=checkbox]"

export interface AppTableProps<TData extends RowData> {
  columns: AppTableColumn<TData>[]
  data: TData[]
  getRowId?: (row: TData, index: number) => string
  onRowClick?: (row: TData, event: React.MouseEvent<HTMLElement>) => void
  /** Shown in place of rows when the data is empty. */
  emptyState?: ReactNode
  className?: string
  /** @default true */
  stickyHeader?: boolean
}

/**
 * The single table seam the app renders through, a thin TanStack Table
 * integration (core row model only) over the ui/table primitives.
 */
export function AppTable<TData extends RowData>({
  columns,
  data,
  getRowId,
  onRowClick,
  emptyState,
  className,
  stickyHeader = true,
}: AppTableProps<TData>) {
  const table = useTable({ features: appTableFeatures, columns, data, getRowId })
  const { rows } = table.getRowModel()

  return (
    <div data-slot="app-table" className="w-full min-w-0">
      {/* className lands on the scroll container so a caller can bound its
          height, which is what lets the sticky header engage. tabIndex keeps
          an overflowing table keyboard-scrollable (WCAG 2.1.1). */}
      <div
        tabIndex={0}
        className={cn("relative w-full overflow-auto rounded-lg border", className)}
      >
        <TableComponent>
          <TableHeader
            className={cn(
              stickyHeader && "sticky top-0 z-30 bg-background",
              // Keep the bottom border visible while sticky via a pseudo-element.
              stickyHeader &&
                "after:absolute after:right-0 after:bottom-0 after:left-0 after:h-px after:bg-border",
            )}
          >
            {table.getHeaderGroups().map(headerGroup => (
              <TableRow key={headerGroup.id}>
                {headerGroup.headers.map(header => (
                  <TableHead key={header.id}>
                    {header.isPlaceholder
                      ? null
                      : flexRender(header.column.columnDef.header, header.getContext())}
                  </TableHead>
                ))}
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {rows.map(row => (
              <TableRow
                key={row.id}
                data-row-id={row.id}
                className={cn(onRowClick && "cursor-pointer")}
                onClick={
                  onRowClick
                    ? event => {
                        if ((event.target as HTMLElement).closest(INTERACTIVE_TARGETS)) return
                        onRowClick(row.original, event)
                      }
                    : undefined
                }
              >
                {row.getAllCells().map(cell => (
                  <TableCell key={cell.id} className="truncate">
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </TableCell>
                ))}
              </TableRow>
            ))}
            {rows.length === 0 && emptyState != null && (
              <TableRow>
                <TableCell colSpan={table.getAllLeafColumns().length}>
                  <div className="flex flex-col items-center justify-center gap-3 py-4">
                    {emptyState}
                  </div>
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </TableComponent>
      </div>
    </div>
  )
}
