/**
 * The raw-client transport queries/index.ts carves out for composite readers,
 * a batching layer rather than a cached read or write.
 *
 * One task per tick instead of one per block.
 *
 * A report mounting a dozen blocks would otherwise queue a dozen background
 * tasks and poll each of them; every fetchStat in the same tick is collected
 * here and sent as a single /statistics/batch, then resolved per caller. Blocks
 * still hold their own react-query entries, so a single edited block refetches
 * alone — as a batch of one.
 */
import { api, unwrap } from "@/lib/api/client"
import { runTask } from "@/lib/api/tasks"
import type { StatisticName } from "./blocks"

/** The statistics wire format: pandas' tight orient with stringified levels. */
export interface TightFrame {
  index: string[][]
  columns: string[][]
  data: (number | null)[][]
  columns_kind: "datetime" | "category"
}

interface Pending {
  statistic: StatisticName
  parameters: Record<string, unknown>
  resolve: (frame: TightFrame) => void
  reject: (error: unknown) => void
}

/** The backend's cap on one batch; more than that is split across tasks. */
const MAX_SPECS = 30

const queues = new Map<string, Pending[]>()

/** One queue per set of networks, since a batch is a request about exactly one set. */
export function fetchStat(
  networkIds: string[],
  statistic: StatisticName,
  parameters: Record<string, unknown> = {},
): Promise<TightFrame> {
  const key = networkIds.join(",")
  return new Promise<TightFrame>((resolve, reject) => {
    const queued = queues.get(key)
    if (queued) {
      queued.push({ statistic, parameters, resolve, reject })
      return
    }
    queues.set(key, [{ statistic, parameters, resolve, reject }])
    queueMicrotask(() => flush(key, networkIds))
  })
}

function flush(key: string, networkIds: string[]) {
  const pending = queues.get(key) ?? []
  queues.delete(key)
  for (let i = 0; i < pending.length; i += MAX_SPECS) {
    void send(networkIds, pending.slice(i, i + MAX_SPECS))
  }
}

/** Per-spec results, keyed by the position we sent them in. */
type BatchResult = {
  data?: Record<string, { ok?: TightFrame; error?: string }>
}

async function send(networkIds: string[], batch: Pending[]) {
  const label = batch.length === 1 ? `Statistics: ${batch[0].statistic}` : `Statistics (${batch.length})`
  try {
    const result = await runTask<BatchResult>(label, async () =>
      unwrap(
        await api.POST("/api/v1/statistics/batch", {
          body: {
            network_ids: networkIds,
            specs: batch.map((p, i) => ({
              key: String(i),
              statistic: p.statistic,
              parameters: p.parameters,
            })),
          },
        }),
      ),
    )
    batch.forEach((p, i) => {
      const entry = result?.data?.[String(i)]
      if (entry?.ok) p.resolve(entry.ok)
      else p.reject(new Error(entry?.error ?? "Statistics returned no data"))
    })
  } catch (error) {
    // The whole task failed, so every caller in it failed with it.
    batch.forEach((p) => p.reject(error))
  }
}
