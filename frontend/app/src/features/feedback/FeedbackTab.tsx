/**
 * Every feedback row, ratings and reports alike, admin only. A rating row
 * opens the conversation snapshot it was taken against. A report row opens
 * its own submit-time context instead, since a report carries neither a
 * message nor a snapshot.
 */
import { useEffect, useState } from "react"
import { Loader2, ThumbsDown, ThumbsUp } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { FacetFilter, ListTable, type FacetOption, type ListColumn } from "@/components/list-controls"
import { ListBody, PAGE_SIZE } from "@/components/list-page"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { DateTime } from "@/components/date-time"
import { humanize } from "@/lib/format"
import { useListState, useOffsetGuard } from "@/components/use-list-state"
import type { FeedbackAdminResponse, MessagePart } from "@/lib/api/client"
import { useAdminFeedback } from "@/lib/api/queries"
import { FEEDBACK_CHIPS } from "./chips"

type FeedbackKind = FeedbackAdminResponse["kind"]

const KIND_OPTIONS: FacetOption[] = [
  { value: "rating", label: "Rating" },
  { value: "bug", label: "Bug" },
  { value: "idea", label: "Idea" },
  { value: "other", label: "Other" },
]

const KIND_VARIANT: Record<FeedbackKind, BadgeVariant> = {
  rating: "info",
  bug: "destructive",
  idea: "warning",
  other: "outline",
}

const chipLabel = (tag: string): string => FEEDBACK_CHIPS.find((c) => c.id === tag)?.label ?? tag

/** The snapshot's own shape (`services/agent/feedback.py`'s `build_snapshot`), read
 * out of the untyped JSON blob the schema carries as `Record<string, unknown>`. */
interface SnapshotMessage {
  role: string
  status: string
  parts: { version: number; parts?: MessagePart[] }
}
interface Snapshot {
  version: number
  model: string | null
  messages: SnapshotMessage[]
}

const FEEDBACK_COLUMNS: ListColumn<FeedbackAdminResponse>[] = [
  {
    value: "rating",
    label: "Rating",
    sortField: "rating",
    cell: (f) =>
      f.rating === 1 ? (
        <ThumbsUp role="img" aria-label="Thumbs up" className="size-3.5 fill-current text-muted-foreground" />
      ) : f.rating === -1 ? (
        <ThumbsDown role="img" aria-label="Thumbs down" className="size-3.5 fill-current text-muted-foreground" />
      ) : null,
  },
  {
    value: "chips",
    label: "Tags",
    cellClassName: "text-sm text-muted-foreground",
    cell: (f) => f.tags.map(chipLabel).join(", "),
  },
  {
    value: "comment",
    label: "Comment",
    cellClassName: "max-w-64",
    cell: (f) => <span className="block truncate">{f.comment ?? "–"}</span>,
  },
  {
    value: "user",
    label: "User",
    cellClassName: "text-sm text-muted-foreground",
    cell: (f) => f.username,
  },
  {
    value: "date",
    label: "Date",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (f) => <DateTime value={f.created_at} />,
  },
]

/** One rated or reported turn, rendered as a role label plus its text and
 * tool-call parts. Every other part kind is silent here, the snapshot is a
 * read of what was said, not a full chat replay. */
function SnapshotTurns({ snapshot }: { snapshot: Snapshot }) {
  return (
    <div className="flex flex-col gap-3">
      {snapshot.messages.map((m, i) => (
        <div key={i} className="flex flex-col gap-1 border-b pb-3 last:border-b-0">
          <span className="text-xs font-medium text-muted-foreground">{humanize(m.role)}</span>
          {(m.parts.parts ?? []).map((part, j) => {
            if (part.type === "text")
              return part.text ? (
                <p key={j} className="whitespace-pre-wrap text-sm">
                  {part.text}
                </p>
              ) : null
            if (part.type === "tool-call")
              return (
                <p key={j} className="font-mono text-xs text-muted-foreground">
                  {part.name}: {part.summary}
                </p>
              )
            return null
          })}
        </div>
      ))}
    </div>
  )
}

/** A row's detail: the snapshot for a rating, the submit-time context for a
 * report. The Sheet stays mounted through a close so its exit animation
 * plays, same trick as the run Jobs tab's JobDrawer. */
function FeedbackDetail({
  feedback,
  onClose,
}: {
  feedback: FeedbackAdminResponse | null
  onClose: () => void
}) {
  const [last, setLast] = useState(feedback)
  useEffect(() => {
    if (feedback) setLast(feedback)
  }, [feedback])
  const shown = feedback ?? last
  if (!shown) return null

  const snapshot = shown.snapshot as unknown as Snapshot | null
  const chips = shown.tags.map(chipLabel)

  return (
    <Sheet
      open={!!feedback}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <SheetContent className="gap-0">
        <SheetHeader className="border-b">
          <SheetTitle>{humanize(shown.kind)}</SheetTitle>
          <SheetDescription>
            {shown.username} · <DateTime value={shown.created_at} />
          </SheetDescription>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-6 py-4">
          {chips.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {chips.map((label) => (
                <Badge key={label} variant="secondary">
                  {label}
                </Badge>
              ))}
            </div>
          )}
          {shown.comment && <p className="text-sm">{shown.comment}</p>}
          {shown.kind === "rating" && snapshot ? (
            <>
              <p className="text-xs text-muted-foreground">Model: {snapshot.model ?? "instance default"}</p>
              <SnapshotTurns snapshot={snapshot} />
            </>
          ) : (
            <dl className="flex flex-col text-sm">
              {Object.entries(shown.context).map(([key, value]) => (
                <div key={key} className="grid grid-cols-fields gap-4 border-b py-2 last:border-b-0">
                  <dt className="text-muted-foreground">{humanize(key)}</dt>
                  <dd className="min-w-0 text-right wrap-anywhere">{String(value)}</dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}

export function FeedbackTab() {
  const { list, setList, params, toggleSort, filtered, clearFilters } = useListState(
    "admin:feedback",
    FEEDBACK_COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["kind"] },
  )
  const { kind, sortBy, sortDir } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminFeedback(params)
  const [selected, setSelected] = useState<FeedbackAdminResponse | null>(null)

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isLoading, setList)

  return (
    <>
      <ListBody
        list={list}
        setList={setList}
        filtered={filtered}
        clearFilters={clearFilters}
        total={total}
        noun="item"
        facets={
          <FacetFilter
            title="Kind"
            options={KIND_OPTIONS}
            selected={kind}
            onChange={(v) => setList({ kind: v, offset: 0 })}
          />
        }
        trailing={isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
      >
        <ListTable
          columns={FEEDBACK_COLUMNS}
          rows={data?.data}
          isLoading={isLoading}
          error={error}
          errorLabel="feedback"
          onRetry={() => void refetch()}
          primaryHeader="Type"
          primarySortField="kind"
          sortBy={sortBy}
          sortDir={sortDir}
          onSort={toggleSort}
          rowKey={(f) => f.id}
          onRowClick={(f) => setSelected(f)}
          rowMenu={() => null}
          renderPrimaryCell={(f) => <Badge variant={KIND_VARIANT[f.kind]}>{humanize(f.kind)}</Badge>}
          empty={
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyDescription>No feedback on this server yet.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          }
          filteredEmpty={
            filtered ? (
              <Empty className="border-0 py-0">
                <EmptyHeader>
                  <EmptyDescription>No feedback matches this filter.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : undefined
          }
        />
      </ListBody>
      <FeedbackDetail feedback={selected} onClose={() => setSelected(null)} />
    </>
  )
}
