/** The project's Map tab: the board's layers stacked over the shared basemap. */
import { useEffect, useMemo, useState } from "react"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import {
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
import { POLL_MS } from "./layers/chart-query"
import { resolveLayers } from "./layers/resolve"
import { LAYER_TYPES } from "./layers/registry"
import { useLayerStates } from "./layers/use-layer-states"
import { boardInstances, buildRows } from "./model"

const NO_SELECTION: ReadonlySet<string> = new Set()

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

  const instances = useMemo(
    () => (board ? boardInstances(board, off, alpha) : []),
    [board, off, alpha],
  )
  const states = useLayerStates(LAYER_TYPES, instances, { projectId, version: board?.version })
  const { layers, groups, bounds } = useMemo(
    () =>
      resolveLayers(LAYER_TYPES, instances, states, {
        isDark,
        time: null,
        selection: NO_SELECTION,
        interaction: "pan",
      }),
    [instances, states, isDark],
  )
  const rows = useMemo(() => (board ? buildRows(board, layers) : []), [board, layers])

  const busy = Object.values(states).some(
    (s) => s.kind === "state" && (s.code === "filling" || s.code === "live"),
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
      layers={layers}
      groups={groups}
      bounds={bounds}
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
