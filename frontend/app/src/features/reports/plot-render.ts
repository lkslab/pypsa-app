/**
 * `usePlotRender` and the batching machinery it sits on, split out of
 * `plot-data.tsx` (which stays JSX-only, `PlotDataProvider`) the same way
 * `load-echarts.ts` splits out of `EChart.tsx`. Fast-refresh only works
 * when a component file exports nothing else, so a hook living alongside
 * one trips the lint rule.
 *
 * `PlotDataProvider` collects every spec that requests data across several
 * microtask turns into one `renderPlotBatch` call (imitating the deleted
 * stat-batcher's collection pattern), split at the backend's `MAX_BATCH_SPECS`
 * cap. A report opening with a dozen charts sends one request instead of a
 * dozen. Each chart still resolves through its own react-query cache entry,
 * so a single node re-rendering later does not touch the others.
 *
 * `usePlotRender` is the seam a node view calls through, its first request
 * for a given hook instance joins the provider's batch window. A spec that
 * changes afterwards (a param or network edit) is not part of that window
 * any more, waiting to join a batch that already closed would just delay a
 * chart the reader is actively looking at, so it resolves through
 * `renderPlot` alone instead.
 */
import { createContext, useContext, useRef } from "react"
import { useQuery } from "@tanstack/react-query"
import { errorMessage, type PlotRender } from "@/lib/api/client"
import { keys } from "@/lib/api/queries/keys"
import { MAX_BATCH_SPECS, renderPlot, renderPlotBatch } from "@/lib/api/queries/plots"
import { isNetworkPath } from "@/lib/network-path"

export interface PlotSpecInput {
  kind: string
  projectId: string
  /** The network's project-relative record path. */
  network: string
  params: Record<string, string>
}

export interface PlotRenderState {
  status: "loading" | "ok" | "error"
  data?: PlotRender
  error?: string
}

interface QueuedSpec {
  spec: PlotSpecInput
  resolve: (data: PlotRender) => void
  reject: (error: unknown) => void
}

export type BatchPlot = (spec: PlotSpecInput) => Promise<PlotRender>

function toRenderRequest(spec: PlotSpecInput) {
  return { kind: spec.kind, project_id: spec.projectId, network: spec.network, params: spec.params }
}

export function createBatcher(): BatchPlot {
  let queue: QueuedSpec[] = []

  async function send(projectId: string, batch: QueuedSpec[]) {
    try {
      const response = await renderPlotBatch(
        projectId,
        batch.map((entry, i) => {
          const { kind, network, params } = entry.spec
          return { key: String(i), kind, network, params }
        }),
      )
      batch.forEach((entry, i) => {
        const item = response.results[String(i)]
        if (item?.ok) entry.resolve(item.ok)
        else entry.reject(new Error(item?.error?.detail ?? "Plot failed to render"))
      })
    } catch (error) {
      // The whole request failed (network error, 5xx), every spec in it failed with it.
      batch.forEach((entry) => entry.reject(error))
    }
  }

  function flush() {
    const pending = queue
    queue = []
    // A batch request names one project, so specs split by project first.
    const byProject = new Map<string, QueuedSpec[]>()
    for (const entry of pending) {
      const group = byProject.get(entry.spec.projectId)
      if (group) group.push(entry)
      else byProject.set(entry.spec.projectId, [entry])
    }
    for (const [projectId, entries] of byProject) {
      for (let i = 0; i < entries.length; i += MAX_BATCH_SPECS) {
        void send(projectId, entries.slice(i, i + MAX_BATCH_SPECS))
      }
    }
  }

  // A sibling node view's own first fetch does not land in the very next
  // microtask after this one's, `ReactNodeViewRenderer` defers each node
  // view's initial mount through its own `queueMicrotask`, and react-query's
  // notify manager adds another hop on top, so two plot nodes parsed from the
  // same document can end up several microtask turns apart even though they
  // mounted from the same synchronous parse. A flush schedules itself
  // `QUIET_HOPS` microtask turns out and, on every further push, cancels
  // itself (via the generation check below) and reschedules from zero, so
  // the batch only actually sends once nothing has joined it for that many
  // turns in a row. All of this settles well within one paint, so the extra
  // turns cost nothing a reader could perceive.
  const QUIET_HOPS = 20
  let generation = 0

  function armFlush(myGeneration: number, hopsLeft: number) {
    queueMicrotask(() => {
      if (myGeneration !== generation) return // superseded by a later push
      if (hopsLeft > 0) {
        armFlush(myGeneration, hopsLeft - 1)
        return
      }
      flush()
    })
  }

  return (spec) =>
    new Promise<PlotRender>((resolve, reject) => {
      queue.push({ spec, resolve, reject })
      generation += 1
      armFlush(generation, QUIET_HOPS)
    })
}

export const PlotBatchContext = createContext<BatchPlot | null>(null)

/**
 * One node view's result for one spec. `useQuery` gives every mounted node
 * sharing the exact same spec one cache entry, `resolvedOnce` tracks this
 * particular hook instance's own history so its first fetch goes through the
 * provider's batch and any later one (this instance re-rendering with a
 * different spec) calls `renderPlot` directly.
 *
 * A spec missing `kind`, `network` or `projectId` (a directive still being
 * authored) never reaches the network at all. The query stays disabled and a
 * directed message comes back synchronously instead.
 */
export function usePlotRender(spec: PlotSpecInput): PlotRenderState {
  const batchPlot = useContext(PlotBatchContext)
  if (!batchPlot) {
    throw new Error("usePlotRender must be used within a PlotDataProvider")
  }

  const resolvedOnce = useRef(false)
  const missingKind = !spec.kind
  const missingNetwork = !spec.network || !spec.projectId
  const badPath = !missingNetwork && !isNetworkPath(spec.network)
  const valid = !missingKind && !missingNetwork && !badPath

  const query = useQuery({
    queryKey: keys.plot(spec.kind, spec.projectId, spec.network, spec.params),
    enabled: valid,
    queryFn: () => {
      const throughBatch = !resolvedOnce.current
      resolvedOnce.current = true
      return throughBatch ? batchPlot(spec) : renderPlot(toRenderRequest(spec))
    },
  })

  if (!valid) {
    // Kind leads when both are missing, a plot naming neither is still
    // being authored, and no kind is the more actionable first thing to
    // fix (network alone, with a known kind, can still resolve to something
    // sensible, a kind alone cannot).
    const error = missingKind
      ? "This plot names no kind"
      : badPath
        ? "This plot's network path is invalid"
        : "This plot names no network"
    return { status: "error", error }
  }
  if (query.isError) return { status: "error", error: errorMessage(query.error) }
  if (!query.data) return { status: "loading" }
  return { status: "ok", data: query.data }
}
