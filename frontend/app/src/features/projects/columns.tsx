import { DateTime } from "@/components/date-time"
import type { ListColumn } from "@/components/list-controls"

/** The Created column every project-owned list shares. */
export function createdColumn<T extends { created_at: string }>(opts?: {
  label?: string
  className?: string
}): ListColumn<T> {
  return {
    value: "created",
    label: opts?.label ?? "Created",
    className: opts?.className,
    sortField: "created_at",
    cellClassName: "min-w-0 truncate text-sm text-muted-foreground",
    cell: (row) => <DateTime value={row.created_at} />,
  }
}
