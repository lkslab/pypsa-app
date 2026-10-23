/**
 * The network tab's Results section (lkslab/pypsa-app#495): the board's
 * figures top first, each a `BoardFigure`. An empty board lists what the
 * catalogue could draw; a network no plot applies to says why. Mounting
 * clears the tab's "new" badge, and a focus request from a chat card scrolls
 * to its entry with a short ring, after one refetch if the entry has not
 * landed yet.
 */
import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { ErrorState } from "@/components/list-rows"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { keys, useBoard, useLedger, useProjectNetwork } from "@/lib/api/queries"
import { networkFileName } from "@/lib/network-path"
import { requestChatMessage } from "@/features/assistant"
import { useBoardFocus } from "@/stores/board-focus"
import { useTabEntry } from "@/stores/tab-context"
import { clearUnseen } from "@/stores/unseen"
import { BoardFigure } from "./BoardFigure"
import { boardFigureId } from "./board-text"
import { EmptyBoard } from "./EmptyBoard"

const RING_MS = 2000

export default function ResultsView({ projectId, path }: { projectId: string; path: string }) {
  const { entry: tab } = useTabEntry()
  const qc = useQueryClient()
  const board = useBoard(projectId, path)
  const empty = board.data?.length === 0
  const ledger = useLedger(projectId, path, empty)
  const network = useProjectNetwork(projectId, path)
  const networkName = network?.name || networkFileName(path)

  // The section on screen is the reader looking, so the tab's badge goes.
  useEffect(() => clearUnseen(tab.key), [tab.key])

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
    if (!target || target.path !== path || !entries) return
    const { entryId } = target
    if (entries.some((e) => e.id === entryId)) {
      take(path)
      retriedFor.current = null
      document.getElementById(boardFigureId(entryId))?.scrollIntoView?.({ behavior: "smooth", block: "start" })
      setRingId(entryId)
      return
    }
    if (retriedFor.current === entryId) {
      take(path)
      return
    }
    retriedFor.current = entryId
    void qc.invalidateQueries({ queryKey: keys.board(projectId, path) })
  }, [target, path, entries, dataUpdatedAt, take, qc, projectId])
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
      body = <EmptyBoard rows={ledger.data} />
    } else {
      body = (
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyTitle>No results to show</EmptyTitle>
            <EmptyDescription>
              {ledger.data.find((r) => r.reason)?.reason ?? "This network has nothing the catalogue can draw."}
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
          path={path}
          network={networkName}
          entry={e}
          focused={ringId === e.id}
          onAdjust={onAdjust}
        />
      ))
  }

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-4xl flex-col gap-8 px-6 py-10">{body}</div>
    </div>
  )
}
