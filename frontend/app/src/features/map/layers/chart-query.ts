/** The bridge between a layer instance and today's chart definition and render route. */
import { chartRenderQuery } from "@/lib/api/queries"
import type { ChartDefinition } from "@/lib/api/types"
import type { LayerInstance, LoadContext, QueryOptions } from "./contract"
import type { LayerSource } from "./source"

/** The 5 s re-ask while a file is still filling to the hub. */
export const POLL_MS = 5000

interface ChartParams {
  form: string
  query: unknown
  style?: unknown
  echarts?: unknown
}

type Source = ChartDefinition["source"]

const isMapSource = (source: string): source is "grid" | "geometry" | "capacity_map" =>
  source === "grid" || source === "geometry" || source === "capacity_map"

/** The chart definition a layer instance renders. */
export function definitionOf(
  instance: Pick<LayerInstance, "type" | "source" | "params">,
): ChartDefinition {
  if (!isMapSource(instance.type)) throw new Error(`layer type "${instance.type}" has no chart`)
  const { form, query, style, echarts } = instance.params as ChartParams
  const rest = {
    form,
    query,
    ...(style === undefined ? {} : { style }),
    ...(echarts === undefined ? {} : { echarts }),
  }
  const path = instance.source.path
  const joinFile =
    instance.type === "geometry"
      ? (query as { join?: { file?: string } } | undefined)?.join?.file
      : undefined
  if (joinFile !== undefined)
    return {
      source: "geometry",
      files: [path, joinFile],
      ...rest,
    } as ChartDefinition
  return (
    instance.type === "capacity_map"
      ? { source: "capacity_map", networks: [path], ...rest }
      : { source: instance.type, files: [path], ...rest }
  ) as ChartDefinition
}

/** Keeps `params` identity per definition so the built-layer cache hits. */
const paramsOf = new WeakMap<ChartDefinition, LayerInstance["params"]>()

/** The inverse of `definitionOf`. */
export function instanceOfDefinition(
  id: string,
  definition: ChartDefinition,
): Omit<LayerInstance, "visible" | "opacity"> {
  const source = definition.source as Source
  if (!isMapSource(source)) throw new Error(`chart source "${source}" is not a map layer`)
  const { form, query, style, echarts } = definition as unknown as ChartParams
  const path =
    "networks" in definition
      ? (definition.networks[0] ?? "")
      : "files" in definition
        ? (definition.files[0] ?? "")
        : ""
  let params = paramsOf.get(definition)
  if (!params) {
    params = {
      form,
      query,
      ...(style === undefined ? {} : { style }),
      ...(echarts === undefined ? {} : { echarts }),
    }
    paramsOf.set(definition, params)
  }
  const layerSource: LayerSource = {
    kind: source === "capacity_map" ? "network" : "file",
    path,
  }
  return {
    id,
    type: source,
    source: layerSource,
    params,
  }
}

/** The render query of an instance's definition. */
export function chartLoad<D>(
  instance: Pick<LayerInstance, "type" | "source" | "params">,
  ctx: LoadContext,
): QueryOptions<D> {
  return chartRenderQuery(
    ctx.projectId,
    definitionOf(instance),
    ctx.version,
  ) as unknown as QueryOptions<D>
}
