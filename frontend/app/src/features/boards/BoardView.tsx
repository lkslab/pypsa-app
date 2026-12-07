/**
 * A scope's board: its figures in order, the hidden line, and the pending, error and empty states.
 * It owns its scroll, as every section of a tab pane does.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useBoard, useProject, useRemoveBoardEntry, useRestoreBoardEntry } from "@/lib/api/queries"
import type { Board, ChartRenderResponse, ScopeKind } from "@/lib/api/types"
import { canEdit } from "@/lib/roles"
import { showChat, tabHref, useChatShowing } from "@/workspace"
import { BoardFigure } from "./BoardFigure"
import { boardScopeKey, useConsumeBoardFocus } from "./focus"
import { HiddenLine } from "./HiddenLine"

const RING_MS = 2000

const RUN_EMPTY = "Ask the assistant for an input figure."
const RUN_HELPER = "Figures read the project's current files, as this run's config names them."

const COMPARE_FEW = "Needs two solved scenarios or horizons."

const SKIP_TEXT: Record<NonNullable<Board["skipped"][number]["skipped"]>, string> = {
  UNSOLVED: "The network is not solved yet.",
  NO_ELECTRICITY: "It has no electricity buses.",
  NO_LOAD: "It has no loads.",
  NO_WEEK: "It has no full week of snapshots.",
  NO_EMISSIONS: "It has no emissions.",
  NO_STORAGE: "It has no storage.",
  NO_GENERATOR: "It has no generators.",
  ONE_TOTAL: "Every value is a single total.",
  TOO_MANY_PERIODS: "It has too many investment periods.",
  NO_TIME_AXIS: "It has no time axis.",
  NOT_FLAT: "It is multi-period or stochastic.",
  TOO_MANY_SNAPSHOTS: "It has too many snapshots; set a window.",
  FEW_MEMBERS: "The run has fewer than two solved scenarios or horizons.",
  TOO_MANY_MEMBERS: "The run has more than twelve solved networks.",
  STOCHASTIC: "A member is a stochastic network.",
}

/** The skip reasons in words, the unsolved one first, each once. */
function skipReasons(skipped: Board["skipped"]): string[] {
  const reasons = [...new Set(skipped.map((s) => s.skipped).filter((r) => r != null))]
  reasons.sort((a, b) => Number(b === "UNSOLVED") - Number(a === "UNSOLVED"))
  return reasons.map((r) => SKIP_TEXT[r])
}

export function BoardView({
  projectId,
  kind,
  scopeId,
  renderAdjust,
  renderExtra,
  renderMapActions,
  refetchInterval,
}: {
  projectId: string
  kind: ScopeKind
  scopeId: string
  /** Fills each figure's Adjust slot. */
  renderAdjust?: (figure: Board["figures"][number], board: Board) => ReactNode
  /** Fills each figure's pill extra slot, given the rendered chart. */
  renderExtra?: (figure: Board["figures"][number], payload: ChartRenderResponse) => ReactNode
  /** Fills each figure's pill map-actions slot, given the rendered chart. */
  renderMapActions?: (figure: Board["figures"][number], payload: ChartRenderResponse) => ReactNode
  /** Polls the board at this interval, for a run that is still live. */
  refetchInterval?: number | false
}) {
  const {
    data: board,
    error,
    isPending,
    refetch,
    isFetching,
  } = useBoard(projectId, kind, scopeId, {
    throwOnError: false,
    refetchInterval,
  })
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)
  const remove = useRemoveBoardEntry(projectId, kind, scopeId)
  const restore = useRestoreBoardEntry(projectId, kind, scopeId)

  const { entryId: wanted, consume } = useConsumeBoardFocus(boardScopeKey(kind, scopeId))
  const [ringed, setRinged] = useState<string | null>(null)
  const refetched = useRef(false)

  useEffect(() => {
    if (!wanted || !board) return
    const el = document.getElementById(`board-${wanted}`)
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" })
      setRinged(wanted)
      refetched.current = false
      consume()
    } else if (!refetched.current) {
      refetched.current = true
      void refetch()
    } else if (!isFetching) {
      refetched.current = false
      consume()
    }
  }, [wanted, board, isFetching, refetch, consume])

  useEffect(() => {
    if (!ringed) return
    const timer = setTimeout(() => setRinged(null), RING_MS)
    return () => clearTimeout(timer)
  }, [ringed])

  const chatShowing = useChatShowing()

  if (isPending) return <Spinner className="py-16" />
  if (!board) {
    return (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>The figures could not be loaded</EmptyTitle>
          <EmptyDescription>{error?.message}</EmptyDescription>
        </EmptyHeader>
        <Button type="button" variant="outline" onClick={() => void refetch()}>
          Retry
        </Button>
      </Empty>
    )
  }

  const hidden = (
    <HiddenLine hidden={board.hidden} onRestore={editable ? (s) => restore.mutate(s) : undefined} />
  )

  const helper =
    kind === "run" ? <p className="px-2 text-sm text-muted-foreground">{RUN_HELPER}</p> : null

  if (board.figures.length === 0) {
    const reasons = kind === "run" ? [RUN_EMPTY] : skipReasons(board.skipped)
    const fewMembers = kind === "compare" && board.skipped.some((s) => s.skipped === "FEW_MEMBERS")
    const mapHref =
      kind === "network"
        ? tabHref({ kind: "network", path: scopeId, projectId }, { section: "map" })
        : null
    const showChatButton = kind === "run" && !chatShowing
    return (
      <div className="h-full overflow-y-auto">
        <div className="flex flex-col gap-4 px-3 py-4">
          {helper}
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No figures yet</EmptyTitle>
              <EmptyDescription>
                {reasons.length === 0
                  ? "Nothing to show."
                  : fewMembers
                    ? COMPARE_FEW
                    : reasons.length === 1
                      ? reasons[0]
                      : kind === "compare"
                        ? "Nothing could be drawn for this comparison:"
                        : "Nothing could be drawn for this network:"}
              </EmptyDescription>
            </EmptyHeader>
            {(reasons.length > 1 || mapHref || showChatButton) && (
              <EmptyContent>
                {reasons.length > 1 && (
                  <ul className="list-disc pl-5 text-left text-sm text-muted-foreground">
                    {reasons.map((r) => (
                      <li key={r}>{r}</li>
                    ))}
                  </ul>
                )}
                {mapHref && (
                  <Button
                    variant="outline"
                    className="max-md:min-h-11"
                    render={<Link to={mapHref} />}
                  >
                    Open map
                  </Button>
                )}
                {showChatButton && (
                  <Button
                    type="button"
                    variant="outline"
                    className="max-md:min-h-11"
                    onClick={() => showChat()}
                  >
                    Show chat
                  </Button>
                )}
              </EmptyContent>
            )}
          </Empty>
          {hidden}
        </div>
      </div>
    )
  }

  return (
    <div className="h-full overflow-y-auto">
      <div className="flex flex-col gap-6 px-3 py-4">
        {helper}
        {board.figures.map((figure) => (
          <BoardFigure
            key={figure.entry_id}
            projectId={projectId}
            version={board.version}
            figure={figure}
            ringed={ringed === figure.entry_id}
            adjust={editable ? renderAdjust?.(figure, board) : undefined}
            extra={renderExtra && ((payload) => renderExtra(figure, payload))}
            mapActions={renderMapActions && ((payload) => renderMapActions(figure, payload))}
            onRemove={editable ? () => remove.mutate(figure.entry_id) : undefined}
          />
        ))}
        {hidden}
      </div>
    </div>
  )
}
