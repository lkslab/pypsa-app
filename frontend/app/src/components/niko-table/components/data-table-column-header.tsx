import React from "react"

import { cn } from "@/lib/utils"
import type { DataTableColumn, RowData } from "../types"

// ============================================================================
// CONTEXT
// ============================================================================

interface TableColumnHeaderContextValue<TData extends RowData, TValue> {
  column: DataTableColumn<TData, TValue>
}

// Erasure type for the untyped context slot - a concrete `RowData` member
// satisfies the constraint without `any`; real callers narrow back via the
// generic accessor below.
const TableColumnHeaderContext = React.createContext<
  TableColumnHeaderContextValue<Record<string, unknown>, unknown> | undefined
>(undefined)

export function useColumnHeaderContext<TData extends RowData, TValue>(
  required: true,
): TableColumnHeaderContextValue<TData, TValue>
export function useColumnHeaderContext<TData extends RowData, TValue>(
  required: false,
): TableColumnHeaderContextValue<TData, TValue> | undefined
export function useColumnHeaderContext<TData extends RowData, TValue>(
  required = true,
) {
  const context = React.useContext(TableColumnHeaderContext) as
    TableColumnHeaderContextValue<TData, TValue> | undefined

  if (required && !context) {
    throw new Error(
      "useColumnHeaderContext must be used within DataTableColumnHeaderRoot",
    )
  }
  return context
}

// ============================================================================
// CONTEXT PROVIDER
// ============================================================================

/**
 * Provider for column header context.
 * Used internally by DataTableHeader to provide context to composable header components.
 */
export function DataTableColumnHeaderRoot<TData extends RowData, TValue>({
  column,
  children,
}: {
  column: DataTableColumn<TData, TValue>
  children: React.ReactNode
}) {
  // Memoize so context subscribers only re-render when `column` identity changes.
  const contextValue = React.useMemo(
    () =>
      ({ column }) as TableColumnHeaderContextValue<
        Record<string, unknown>,
        unknown
      >,
    [column],
  )
  return (
    <TableColumnHeaderContext.Provider value={contextValue}>
      {children}
    </TableColumnHeaderContext.Provider>
  )
}

// ============================================================================
// ROOT COMPONENT
// ============================================================================

export type DataTableColumnHeaderProps = React.HTMLAttributes<HTMLDivElement>

/**
 * Composable Column Header container.
 */
export function DataTableColumnHeader({
  className,
  children,
  ...props
}: DataTableColumnHeaderProps) {
  return (
    <div
      className={cn(
        // `min-w-0` lets the header shrink below its content so the title's
        // `truncate` engages. Without it, a narrow (resized/auto-fit) column's
        // label overflows into the next header cell instead of ellipsizing.
        "group flex w-full min-w-0 items-center justify-between gap-1",
        className,
      )}
      {...props}
    >
      {children}
    </div>
  )
}

DataTableColumnHeaderRoot.displayName = "DataTableColumnHeaderRoot"
DataTableColumnHeader.displayName = "DataTableColumnHeader"
