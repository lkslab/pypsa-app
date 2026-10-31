/**
 * Loads the full echarts build once per page, apart from EChart.tsx so the export passes the fast-refresh lint rule.
 */
import type * as EchartsNamespace from "echarts"

export type EchartsModule = typeof EchartsNamespace

let echartsPromise: Promise<EchartsModule> | null = null

/**
 * A rejection (a chunk request lost to a network blip) clears the cached
 * promise instead of caching the rejection forever, so the next mount's
 * `loadEcharts()` call retries the import rather than replaying the same
 * failure indefinitely.
 */
export function loadEcharts(): Promise<EchartsModule> {
  echartsPromise ??= import("echarts").catch((error: unknown) => {
    echartsPromise = null
    throw error
  })
  return echartsPromise
}
