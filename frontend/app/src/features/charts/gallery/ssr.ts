/** Server-side SVG rendering of a gallery fixture: the same compile path as the app, minus the DOM. Node tooling only. */
import * as echarts from "echarts"
import type { ChartRenderResponse } from "@/lib/api/types"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { BASEMAPS } from "../basemaps"
import { compileChart } from "../compilers"
import { chartStyle } from "../style"

async function registerBasemap(id: string): Promise<void> {
  if (echarts.getMap(id)) return
  const load = BASEMAPS[id]
  if (!load) throw new Error(`no basemap named "${id}"`)
  echarts.registerMap(id, (await load()).default)
}

async function ensureBasemap(payload: ChartRenderResponse): Promise<void> {
  if (payload.data.kind === "geo") await registerBasemap(payload.data.basemap)
}

export async function renderFixture(
  payload: ChartRenderResponse,
  mode: "light" | "dark",
  width = 900,
): Promise<{ svg: string; graphic: unknown }> {
  await ensureBasemap(payload)
  const isDark = mode === "dark"
  const compiled = compileChart(payload, { width, isDark, style: chartStyle(payload, isDark) })
  for (const { key, geojson } of compiled.maps ?? []) echarts.registerMap(key, geojson)
  if (compiled.basemap) await registerBasemap(compiled.basemap)
  const instance = echarts.init(null, undefined, {
    renderer: "svg",
    ssr: true,
    width,
    height: compiled.height,
  })
  let dispose: (() => void) | undefined
  try {
    instance.setOption({
      ...compiled.option,
      animation: false,
      backgroundColor: chartTheme(isDark).surface,
    })
    dispose = compiled.afterRender?.(instance)
    const svg = instance.renderToSVGString()
    return { svg, graphic: (instance.getOption() as { graphic?: unknown }).graphic }
  } finally {
    dispose?.()
    instance.dispose()
  }
}

export async function renderFixtureSvg(
  payload: ChartRenderResponse,
  mode: "light" | "dark",
  width = 900,
): Promise<string> {
  return (await renderFixture(payload, mode, width)).svg
}
