/**
 * The Figure slash item's picker: lists a project's figure bundles (the
 * `GET .../figures` route, `useProjectFigures`) newest first, filterable by
 * title and subtitle. Picking a row hands the bundle's id to the caller's own
 * `insert` (see `stores/dialogs.ts`'s `insertFigure` request, raised by
 * `slash-items.ts`'s "Figure" item) and closes, the same shape `SwapNetworkDialog`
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
import { requestNewChat } from "@/features/assistant"
import { useProjectFigures } from "@/lib/api/queries"

function networksLabel(networks: unknown[] | "custom"): string {
  if (networks === "custom") return "custom"
  return `${networks.length} network${networks.length === 1 ? "" : "s"}`
}

export function InsertFigureDialog({
  projectId,
  insert,
  open,
  onOpenChange,
}: {
  projectId: string
  /** Replaces the caller's captured block with the chosen bundle's figure node. */
  insert: (figureId: string) => void
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { data: figures, isLoading, error, refetch } = useProjectFigures(projectId)
  const [query, setQuery] = useState("")

  // The route already orders newest-updated first; re-sort defensively so a
  // stale cache entry (a different query's ordering) never leaks through here.
  const sorted = useMemo(
    () => [...(figures ?? [])].sort((a, b) => b.updated_at.localeCompare(a.updated_at)),
    [figures],
  )

  const q = query.trim().toLowerCase()
  const filtered = q
    ? sorted.filter(
        (f) => f.title.toLowerCase().includes(q) || (f.subtitle ?? "").toLowerCase().includes(q),
      )
    : sorted

  const pick = (figureId: string) => {
    insert(figureId)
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
          <DialogTitle>Insert figure</DialogTitle>
          <DialogDescription>Pick one of this project's figures to insert.</DialogDescription>
        </DialogHeader>
        {isLoading ? (
          <Spinner className="py-8" delay={0} />
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} />
        ) : sorted.length === 0 ? (
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyTitle>No figures yet</EmptyTitle>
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
              aria-label="Filter figures"
              placeholder="Filter by title or subtitle"
              value={query}
              onChange={setQuery}
              autoFocus
            />
            <DialogBody className="max-h-80">
              <div className="-mx-2 flex flex-col">
                {filtered.map((f) => (
                  <Row
                    key={f.figure_id}
                    label={f.title}
                    subtitle={f.subtitle ?? undefined}
                    trailing={
                      <span className="text-2xs text-muted-foreground">{networksLabel(f.networks)}</span>
                    }
                    onClick={() => pick(f.figure_id)}
                  />
                ))}
                {filtered.length === 0 && <EmptyList>No figures match.</EmptyList>}
              </div>
            </DialogBody>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
