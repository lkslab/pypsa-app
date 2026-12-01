/** The project's Map tab: the board's input layers stacked over the shared basemap. */
import { useEffect, useMemo, useState } from "react"
import { useQueries } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { fileStateText, type InputPayload } from "@/features/charts"
import {
  chartRenderQuery,
  fileState,
  useBoard,
  useProject,
  useProjectRuns,
  useRemoveBoardEntry,
  useReorderBoard,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { useIsDark } from "@/lib/theme"
import { useAuth } from "@/stores/auth"
import { useDescriptor, useTabField } from "@/workspace"
import { EmptyMap } from "./EmptyMap"
import { LayerPanel } from "./LayerPanel"
import { MapStage } from "./MapStage"
import { buildRows, type LayerRender } from "./model"

const POLL_MS = 5000

export default function MapTab() {
  const { projectId } = useDescriptor("map")
  const isDark = useIsDark()
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)
  const [cam, setCam] = useTabField("cam")
  const [off, setOff] = useTabField("off")
  const [alpha, setAlpha] = useTabField("alpha")
  const [panel, setPanel] = useTabField("panel")
  const [poll, setPoll] = useState(false)
  const {
    data: board,
    error,
    isPending,
    refetch,
  } = useBoard(projectId, "map", projectId, {
    throwOnError: false,
    refetchInterval: poll ? POLL_MS : false,
  })
  const { runsEnabled } = useAuth()
  const { data: runs } = useProjectRuns(projectId, {
    enabled: runsEnabled,
    throwOnError: false,
  })
  const remove = useRemoveBoardEntry(projectId, "map", projectId)
  const reorder = useReorderBoard(projectId, "map", projectId)

  const figures = useMemo(() => board?.figures ?? [], [board])
  const renders = useQueries({
    queries: figures.map((f) => ({
      ...chartRenderQuery(projectId, f.definition, board?.version),
      throwOnError: false,
      refetchInterval: (q: { state: { error: unknown } }) => {
        const state = fileState(q.state.error)?.state
        return state === "filling" || state === "live" ? POLL_MS : false
      },
    })),
    combine: (results) =>
      results.map((r): LayerRender => {
        if (r.data) return { kind: "ready", payload: r.data as unknown as InputPayload }
        if (r.error) {
          const state = fileState(r.error)
          return {
            kind: "state",
            text: state ? fileStateText(state) : r.error.message,
            code: state?.state,
          }
        }
        return { kind: "pending" }
      }),
  })

  const byEntry = useMemo(
    () => Object.fromEntries(figures.map((f, i) => [f.entry_id, renders[i]!])),
    [figures, renders],
  )
  const rows = useMemo(
    () => (board ? buildRows(board, byEntry, off, alpha, isDark) : []),
    [board, byEntry, off, alpha, isDark],
  )

  const busy = renders.some(
    (r) => r.kind === "state" && (r.code === "filling" || r.code === "live"),
  )
  useEffect(() => setPoll(busy), [busy])

  if (isPending) return <Spinner className="py-16" />
  if (!board) {
    return (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>The map could not be loaded</EmptyTitle>
          <EmptyDescription>{error?.message}</EmptyDescription>
        </EmptyHeader>
        <Button type="button" variant="outline" onClick={() => void refetch()}>
          Retry
        </Button>
      </Empty>
    )
  }

  return (
    <MapStage
      rows={rows}
      viewport={cam}
      onViewport={setCam}
      panel={panel}
      onPanel={setPanel}
      empty={<EmptyMap projectId={projectId} runId={runs?.data[0]?.id} />}
      renderPanel={(close) => (
        <LayerPanel
          rows={rows}
          editable={editable}
          onToggle={(id) => setOff(off.includes(id) ? off.filter((o) => o !== id) : [...off, id])}
          onOpacity={(id, v) => setAlpha({ ...alpha, [id]: v })}
          onRemove={(id) => remove.mutate(id)}
          onReorder={(topFirst) => reorder.mutate({ entry_ids: [...topFirst].reverse() })}
          onClose={close}
        />
      )}
    />
  )
}
