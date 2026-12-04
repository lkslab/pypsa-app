/**
 * Loading placeholders for the routed pages, all built on the shared Skeleton.
 * They hold the layout while a query settles so the page does not flash empty.
 */
import { Card } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"

/** Centered fading bars, the fallback while a route chunk loads. */
export function PageSkeleton() {
  return (
    <div className="flex h-viewport-60 flex-col items-center justify-center gap-3">
      <Skeleton className="h-4 w-48" />
      <Skeleton className="h-3 w-32 opacity-60" />
      <Skeleton className="h-3 w-56 opacity-40" />
    </div>
  )
}

/**
 * Placeholder body rows at the list-table geometry. Rendered inside a
 * `TableBody`, so ListTable can draw it under its own real header.
 */
export function SkeletonRows({ rows, columns }: { rows: number; columns: number }) {
  return (
    <>
      {Array.from({ length: rows }).map((_, r) => (
        <TableRow key={r}>
          {Array.from({ length: columns }).map((_, c) => (
            <TableCell key={c} className="px-4 py-3">
              <Skeleton className="h-4 w-24" />
            </TableCell>
          ))}
        </TableRow>
      ))}
    </>
  )
}

/** The shape of a list table before its columns are even known. */
export function TableSkeleton({ rows = 5, columns = 6 }: { rows?: number; columns?: number }) {
  return (
    <Card className="gap-0 py-0">
      <Table>
        <TableHeader>
          <TableRow>
            {Array.from({ length: columns }).map((_, i) => (
              <TableHead key={i} className="px-4">
                <Skeleton className="h-4 w-16" />
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          <SkeletonRows rows={rows} columns={columns} />
        </TableBody>
      </Table>
    </Card>
  )
}

/** A detail header block over a large content block, the run tab before it loads. */
export function DetailSkeleton() {
  return (
    <div className="flex h-full flex-col gap-4 p-6">
      <Card className="gap-4 p-4">
        <div className="flex items-center gap-4">
          <Skeleton className="h-6 w-20 rounded-full" />
          <Skeleton className="h-5 w-64" />
        </div>
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <Skeleton className="h-4 w-32" />
          <Skeleton className="h-4 w-24" />
          <Skeleton className="h-4 w-28" />
          <Skeleton className="h-4 w-20" />
        </div>
      </Card>
      <Skeleton className="min-h-0 flex-1 rounded-lg" />
    </div>
  )
}

/** The rail and a few rows' worth of bars while the list loads. */
export function InstanceSettingsSkeleton() {
  return (
    <div className="flex gap-8" aria-busy="true">
      <div className="flex w-40 shrink-0 flex-col gap-2">
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-8 w-full" />
        ))}
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-6">
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="flex flex-col gap-2">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="h-3 w-64" />
            <Skeleton className="h-9 w-full max-w-sm" />
          </div>
        ))}
      </div>
    </div>
  )
}
