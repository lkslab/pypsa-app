/**
 * The Chart slash item's picker: lists a project's stored charts (the
 * `GET .../charts` route, `useProjectCharts`) newest first, filterable by
 * title and recipe. Picking a row hands the chart's id to the caller's own
 * `insert` (see `stores/dialogs.ts`'s `insertChart` request, raised by
 * `slash-items.ts`'s "Chart" item) and closes, the same shape `SwapNetworkDialog`
 * uses: this dialog owns no editor state of its own, the caller's `insert`
 * does the actual document edit.
 */
import { useMemo, useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { DialogBody } from "@/components/DialogBody"
import { SearchInput } from "@/components/list-controls"
import { EmptyList, ErrorState, Row } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import type { ChartListItem } from "@/lib/api/client"
import { requestNewChat } from "@/features/assistant"
import { useProjectCharts } from "@/features/charts"

const titleOf = (chart: ChartListItem): string => {
  const title = (chart.meta as { title?: unknown }).title
  return typeof title === "string" && title ? title : chart.recipe
}

function networksLabel(networks: string[]): string {
  return `${networks.length} network${networks.length === 1 ? "" : "s"}`
}

export function InsertChartDialog({
  projectId,
  insert,
  open,
  onOpenChange,
}: {
  projectId: string
  /** Replaces the caller's captured block with the chosen chart's node. */
  insert: (chartId: string) => void
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { data: charts, isLoading, error, refetch } = useProjectCharts(projectId)
  const [query, setQuery] = useState("")

  // The route already orders newest first; re-sort defensively so a stale
  // cache entry (a different query's ordering) never leaks through here.
  const sorted = useMemo(
    () => [...(charts ?? [])].sort((a, b) => b.created_at.localeCompare(a.created_at)),
    [charts],
  )

  const q = query.trim().toLowerCase()
  const filtered = q
    ? sorted.filter(
        (c) => titleOf(c).toLowerCase().includes(q) || c.recipe.toLowerCase().includes(q),
      )
    : sorted

  const pick = (chartId: string) => {
    insert(chartId)
    onOpenChange(false)
  }

  const askAssistant = () => {
    onOpenChange(false)
    requestNewChat(projectId)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Insert chart</DialogTitle>
          <DialogDescription>Pick one of this project's charts to insert.</DialogDescription>
        </DialogHeader>
        {isLoading ? (
          <Spinner className="py-8" delay={0} />
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} />
        ) : sorted.length === 0 ? (
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyTitle>No charts yet</EmptyTitle>
              <EmptyDescription>Ask the assistant to create one.</EmptyDescription>
            </EmptyHeader>
            <EmptyContent>
              <Button variant="outline" size="sm" onClick={askAssistant}>
                Ask the assistant
              </Button>
            </EmptyContent>
          </Empty>
        ) : (
          <>
            <SearchInput
              aria-label="Filter charts"
              placeholder="Filter by title or recipe"
              value={query}
              onChange={setQuery}
              autoFocus
            />
            <DialogBody className="max-h-80">
              <div className="-mx-2 flex flex-col">
                {filtered.map((c) => (
                  <Row
                    key={c.id}
                    label={titleOf(c)}
                    subtitle={c.recipe}
                    trailing={
                      <span className="text-2xs text-muted-foreground">{networksLabel(c.network_ids)}</span>
                    }
                    onClick={() => pick(c.id)}
                  />
                ))}
                {filtered.length === 0 && <EmptyList>No charts match.</EmptyList>}
              </div>
            </DialogBody>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
