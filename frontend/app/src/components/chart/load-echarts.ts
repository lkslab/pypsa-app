/**
 * Loads the full echarts build and its dark theme, once per page. Kept in
 * its own module (not EChart.tsx) so exporting `loadEcharts` for a direct
 * test of its cache-clearing behavior doesn't trip the fast-refresh
 * "only export components" lint rule, which flags any non-component export
 * from a component file.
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
  echartsPromise ??= Promise.all([import("echarts"), import("echarts/theme/dark")])
    .then(([mod]) => mod)
    .catch((error: unknown) => {
      echartsPromise = null
      throw error
    })
  return echartsPromise
}
