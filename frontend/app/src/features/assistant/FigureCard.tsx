/**
 * A session's figure.json chart in the chat: fetches the spec by id and
 * renders it through `FigureCardView`, posting any render failure back to the
 * session once per figure and message so a retrying model's history carries it.
 */
import { useCallback, useMemo } from "react"
import type { FigureSpec } from "@/components/chart"
import type { FigurePart } from "@/lib/api/client"
import { useFigureSpec, useReportFigureRenderFailure } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useParams } from "react-router"
import { useFocusedNetworkPath } from "@/stores/tabs"
import { FigureCardView } from "./FigureCardView"
import { markFailureReported, wasFailureReported } from "./figure-render-failures"

// Matches `FigureRenderFailure.error`'s `max_length` server-side.
const RENDER_FAILURE_MAX_LENGTH = 2000

export function FigureCard({ sessionId, part }: { sessionId: string; part: FigurePart }) {
  const { data, isLoading, error: loadError } = useFigureSpec(sessionId, part.figure_id)
  const spec = data as FigureSpec | undefined
  const { projectId } = useParams()
  const networkPath = useFocusedNetworkPath()
  const { colorFor, nameFor } = useCarrierColors(projectId, networkPath)
  const style = useMemo(() => ({ colorFor, nameFor }), [colorFor, nameFor])
  const { mutate: report } = useReportFigureRenderFailure(sessionId)

  // A bind error means the client and the stored spec disagree on a contract
  // the server-side validator already should have caught; a probe failure
  // means the chart cannot answer a hover. Both are worth one report, deduped
  // the same way, so a stream replace under the same id re-reports only a
  // new message.
  const onRenderFailure = useCallback(
    (error: string) => {
      const truncated = error.slice(0, RENDER_FAILURE_MAX_LENGTH)
      const key = `${part.figure_id}:${truncated}`
      if (wasFailureReported(key)) return
      markFailureReported(key)
      report({ figureId: part.figure_id, error: truncated })
    },
    [part.figure_id, report],
  )

  return (
    <FigureCardView
      name={part.name}
      caption={part.caption}
      spec={spec}
      isLoading={isLoading}
      loadError={!!loadError}
      figureStyle={style}
      onRenderFailure={onRenderFailure}
    />
  )
}
