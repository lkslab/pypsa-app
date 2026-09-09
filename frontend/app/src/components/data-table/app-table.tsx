import type { ReactNode } from "react"
import { DataTable } from "@/components/niko-table/core/data-table"
import { DataTableRoot, type DataTableConfig } from "@/components/niko-table/core/data-table-root"
import {
  DataTableBody,
  DataTableEmptyBody,
  DataTableHeader,
} from "@/components/niko-table/core/data-table-structure"
import {
  DataTableVirtualizedBody,
  DataTableVirtualizedEmptyBody,
} from "@/components/niko-table/core/data-table-virtualized-structure"
import type { DataTableColumnDef, RowData } from "@/components/niko-table/types"

/**
 * Row count past which the virtualized body earns its fixed-height scroll
 * container. Below it the plain body renders every row, which lets the table
 * grow with its content and paginate above it.
 */
export const VIRTUALIZE_THRESHOLD = 500

/** Scroll-container height used for virtualization when the caller gives none. */
const DEFAULT_VIRTUAL_HEIGHT = 600

export interface AppTableProps<TData extends RowData> {
  columns: DataTableColumnDef<TData>[]
  data: TData[]
  /** niko feature toggles (sorting, filters, selection, pagination, …). */
  config?: DataTableConfig
  isLoading?: boolean
  getRowId?: (row: TData, index: number) => string
  onRowClick?: (row: TData, event: React.MouseEvent<HTMLElement>) => void
  renderRowContextMenu?: (row: TData) => ReactNode
  /** Shown in place of rows when the data is empty. */
  emptyState?: ReactNode
  className?: string
  /** Fixed scroll-container height. Required for the virtualizer to measure. */
  height?: number | string
  maxHeight?: number | string
  /** @default true */
  stickyHeader?: boolean
  /** Estimated row height for the virtualizer. */
  estimateSize?: number
  overscan?: number
}

/**
 * The single table seam the app renders through. Composes the niko core and
 * swaps in the virtualized body once the data crosses VIRTUALIZE_THRESHOLD, so
 * callers never reach for niko internals or decide on virtualization themselves.
 */
export function AppTable<TData extends RowData>({
  columns,
  data,
  config,
  isLoading,
  getRowId,
  onRowClick,
  renderRowContextMenu,
  emptyState,
  className,
  height,
  maxHeight,
  stickyHeader = true,
  estimateSize,
  overscan,
}: AppTableProps<TData>) {
  const virtualized = data.length > VIRTUALIZE_THRESHOLD
  const containerHeight = height ?? (virtualized ? DEFAULT_VIRTUAL_HEIGHT : undefined)

  return (
    <DataTableRoot<TData, unknown>
      columns={columns}
      data={data}
      config={config}
      isLoading={isLoading}
      getRowId={getRowId}
      className={className}
    >
      <div data-slot="app-table" data-virtualized={String(virtualized)}>
        <DataTable height={containerHeight} maxHeight={maxHeight}>
          <DataTableHeader sticky={stickyHeader} />
          {virtualized ? (
            <DataTableVirtualizedBody<TData>
              onRowClick={onRowClick}
              renderRowContextMenu={renderRowContextMenu}
              estimateSize={estimateSize}
              overscan={overscan}
            >
              {emptyState != null && (
                <DataTableVirtualizedEmptyBody>{emptyState}</DataTableVirtualizedEmptyBody>
              )}
            </DataTableVirtualizedBody>
          ) : (
            <DataTableBody<TData>
              onRowClick={onRowClick}
              renderRowContextMenu={renderRowContextMenu}
            >
              {emptyState != null && <DataTableEmptyBody>{emptyState}</DataTableEmptyBody>}
            </DataTableBody>
          )}
        </DataTable>
      </div>
    </DataTableRoot>
  )
}
