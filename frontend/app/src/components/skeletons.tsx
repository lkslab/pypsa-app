/**
 * Loading placeholders for the routed pages, all built on the shared Skeleton.
 * They hold the layout while a query settles so the page does not flash empty.
 */
import { Card } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"

/** Centered fading bars, the fallback while a route chunk loads. */
export function PageSkeleton() {
  return (
    <div className="flex h-[60vh] flex-col items-center justify-center gap-3">
      <Skeleton className="h-4 w-48" />
      <Skeleton className="h-3 w-32 opacity-60" />
      <Skeleton className="h-3 w-56 opacity-40" />
    </div>
  )
}

/** The shape of a list table before its rows arrive. */
export function TableSkeleton({ rows = 5, columns = 6 }: { rows?: number; columns?: number }) {
  return (
    <Card className="overflow-hidden py-0">
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr className="border-b bg-muted/30">
              {Array.from({ length: columns }).map((_, i) => (
                <th key={i} className="h-12 px-4 text-left align-middle">
                  <Skeleton className="h-4 w-16" />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Array.from({ length: rows }).map((_, r) => (
              <tr key={r} className="border-b border-border/50">
                {Array.from({ length: columns }).map((_, c) => (
                  <td key={c} className="p-4">
                    <Skeleton className="h-4 w-24" />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

/** A detail header block over a large content block, the run page before it loads. */
export function DetailSkeleton() {
  return (
    <div className="flex h-full flex-col gap-4 p-6">
      <Card className="gap-4 p-6">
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
