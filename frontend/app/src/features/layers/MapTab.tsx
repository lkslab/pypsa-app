/** The project's Map tab: the board's input layers stacked over the shared basemap. */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import { useQueries } from "@tanstack/react-query"
import { MapCanvas, type MapCanvasHandle, type SceneHover } from "@/components/map"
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
  useVersion,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { useIsDark } from "@/lib/theme"
import { useAuth } from "@/stores/auth"
import { useDescriptor, useTabField } from "@/workspace"
import { EmptyMap } from "./EmptyMap"
import { LayerPanel } from "./LayerPanel"
import { LayersHover } from "./LayersHover"
import { LayersPalette } from "./LayersPalette"
import { buildRows, buildScene, hoverBlocks, type LayerRender } from "./model"

const POLL_MS = 5000
/** Tailwind `@3xl` container breakpoint, below which the panel collapses to an overlay. */
const NARROW_PX = 768

/** True while the element is narrower than the `@3xl` breakpoint. */
function useNarrow(ref: { current: HTMLElement | null }, active: boolean) {
  const [narrow, setNarrow] = useState(false)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el || !active) return
    const measure = () => setNarrow(el.clientWidth > 0 && el.clientWidth < NARROW_PX)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [ref, active])
  return narrow
}

export default function MapTab() {
  const { projectId } = useDescriptor("map")
  const isDark = useIsDark()
  const { data: version } = useVersion({ throwOnError: false })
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
  const { scene, bounds } = useMemo(() => buildScene(rows), [rows])

  const busy = renders.some(
    (r) => r.kind === "state" && (r.code === "filling" || r.code === "live"),
  )
  useEffect(() => setPoll(busy), [busy])

  const [hover, setHover] = useState<SceneHover | null>(null)
  const handle = useRef<MapCanvasHandle>(null)
  const frame = useRef<HTMLDivElement>(null)
  const narrow = useNarrow(frame, !isPending && !!board)
  const [sheet, setSheet] = useState(false)
  const shown = narrow ? sheet : panel
  const setShown = narrow ? setSheet : setPanel
  const styleUrls = useMemo(
    () => ({
      light: version?.map_style_url || null,
      dark: version?.map_style_url_dark || null,
    }),
    [version?.map_style_url, version?.map_style_url_dark],
  )
  const blocks = hover ? hoverBlocks(rows, hover.picks) : []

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
    <div ref={frame} className="absolute inset-0 overflow-hidden">
      <MapCanvas
        interleaved
        multiPick
        mode="pan"
        viewport={cam}
        fitBounds={bounds}
        scene={scene}
        styleUrls={styleUrls}
        onPick={() => {}}
        onLasso={() => {}}
        onViewport={(v) => setCam(v)}
        onHover={setHover}
        handleRef={handle}
      >
        {rows.length === 0 ? (
          <EmptyMap projectId={projectId} runId={runs?.data[0]?.id} />
        ) : (
          <div className="@container pointer-events-none absolute inset-0 z-10">
            <div className="absolute inset-y-2 right-2 z-20 flex flex-col items-end gap-2">
              {shown && (
                <LayerPanel
                  rows={rows}
                  editable={editable}
                  onToggle={(id) =>
                    setOff(off.includes(id) ? off.filter((o) => o !== id) : [...off, id])
                  }
                  onOpacity={(id, v) => setAlpha({ ...alpha, [id]: v })}
                  onRemove={(id) => remove.mutate(id)}
                  onReorder={(topFirst) => reorder.mutate({ entry_ids: [...topFirst].reverse() })}
                  onClose={() => setShown(false)}
                />
              )}
            </div>
            {hover && (
              <LayersHover
                blocks={blocks}
                x={hover.x}
                y={hover.y}
                frame={{
                  width: frame.current?.clientWidth ?? 0,
                  height: frame.current?.clientHeight ?? 0,
                }}
              />
            )}
            <div className="pointer-events-auto">
              <LayersPalette
                panel={shown}
                onShow={() => setShown(true)}
                onFit={() => handle.current?.fit()}
              />
            </div>
          </div>
        )}
      </MapCanvas>
    </div>
  )
}
