/**
 * A board (lkslab/pypsa-app#495, #496): a network's Results section, or the
 * Inputs section of a run or of a study's planned run. The board's figures
 * top first, each a `BoardFigure`; an empty board says no figure is up yet,
 * and a scope nothing applies to says why. Mounting clears the tab's
 * "new" badge, and a focus request from a chat card scrolls to its entry with
 * a short ring, after one refetch if the entry has not landed yet.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { ErrorState } from "@/components/list-rows"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { keys, useBoard, useLedger } from "@/lib/api/queries"
import { scopeKey, scopeSection, type BoardScope } from "@/lib/board-scope"
import { requestChatMessage } from "@/features/assistant"
import { useBoardFocus } from "@/stores/board-focus"
import { useTabEntry } from "@/stores/tab-context"
import { clearUnseen } from "@/stores/unseen"
import { BoardFigure } from "./BoardFigure"
import { boardFigureId } from "./board-text"

const RING_MS = 2000

export interface BoardViewProps {
  projectId: string
  /** Memoised by the caller: the focus effect re-runs when its identity changes. */
  scope: BoardScope
  /** What the board belongs to, by name, for the Adjust message. */
  name: string
  /** How a reason's fallback names the scope ("this network", "this run"). */
  subject: string
  /** The empty state's title when the scope can draw nothing. */
  emptyTitle: string
  /** A line above the board, e.g. what a planned run's maps frame. */
  header?: ReactNode
}

export function BoardView({ projectId, scope, name, subject, emptyTitle, header }: BoardViewProps) {
  const { entry: tab } = useTabEntry()
  const qc = useQueryClient()
  const board = useBoard(projectId, scope)
  const empty = board.data?.length === 0
  const ledger = useLedger(projectId, scope, empty)
  const here = scopeKey(scope)

  // The section on screen is the reader looking, so this section's badge goes
  // (a run tab's other board keeps its own).
  const section = scopeSection(scope)
  useEffect(() => clearUnseen(tab.key, section), [tab.key, section])

  // A chat card asked for one entry: scroll to it once the board holds it.
  // An entry the board does not list yet gets one refetch, since the card's
  // own part can beat the board's invalidation landing.
  const target = useBoardFocus((s) => s.target)
  const take = useBoardFocus((s) => s.take)
  const [ringId, setRingId] = useState<string | null>(null)
  const retriedFor = useRef<string | null>(null)
  // Keyed on the fetch time, not the data: an unchanged refetch keeps the same
  // array identity, and the second look is what releases a request for an
  // entry that never lands.
  const { data: entries, dataUpdatedAt } = board
  useEffect(() => {
    if (!target || target.scope !== here || !entries) return
    const { entryId } = target
    if (entries.some((e) => e.id === entryId)) {
      take(scope)
      retriedFor.current = null
      document.getElementById(boardFigureId(entryId))?.scrollIntoView?.({ behavior: "smooth", block: "start" })
      setRingId(entryId)
      return
    }
    if (retriedFor.current === entryId) {
      take(scope)
      return
    }
    retriedFor.current = entryId
    void qc.invalidateQueries({ queryKey: keys.board(projectId, scope) })
  }, [target, here, scope, entries, dataUpdatedAt, take, qc, projectId])
  useEffect(() => {
    if (!ringId) return
    const timer = setTimeout(() => setRingId(null), RING_MS)
    return () => clearTimeout(timer)
  }, [ringId])

  const onAdjust = (message: string) => requestChatMessage(projectId, message)

  let body
  if (board.isPending) {
    body = (
      <div className="flex justify-center py-6">
        <Spinner />
      </div>
    )
  } else if (board.error) {
    body = <ErrorState error={board.error} onRetry={() => void board.refetch()} className="rounded-lg border p-6" />
  } else if (empty) {
    if (ledger.isPending) {
      body = (
        <div className="flex justify-center py-6">
          <Spinner />
        </div>
      )
    } else if (ledger.error) {
      body = <ErrorState error={ledger.error} onRetry={() => void ledger.refetch()} className="rounded-lg border p-6" />
    } else if (ledger.data.some((r) => r.available)) {
      body = (
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyTitle>No figures yet</EmptyTitle>
            <EmptyDescription>Figures appear here as the assistant draws them.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      )
    } else {
      body = (
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyTitle>{emptyTitle}</EmptyTitle>
            <EmptyDescription>
              {ledger.data.find((r) => r.reason)?.reason ?? `Nothing can be drawn for ${subject} yet.`}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      )
    }
  } else {
    body = [...board.data]
      .sort((a, b) => a.position - b.position)
      .map((e) => (
        <BoardFigure
          key={e.id}
          projectId={projectId}
          scope={scope}
          board={name}
          entry={e}
          focused={ringId === e.id}
          onAdjust={onAdjust}
        />
      ))
  }

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-4xl flex-col gap-8 px-6 py-10">
        {header}
        {body}
      </div>
    </div>
  )
}

export default BoardView
