/** What a layer type provides to the map. */
import type { ComponentType } from "react"
import type { UseQueryOptions } from "@tanstack/react-query"
import type { z } from "zod"
import type { Bounds, PickMode, Scene, ScenePick } from "@/components/map"
import type { LayerHover, LayerLegend } from "./presentation"
import type { LayerSource } from "./source"

export type { LayerSource }

/** A `queryOptions(...)` result with an open key type. */
// oxlint-disable-next-line typescript/no-explicit-any
export type QueryOptions<D> = UseQueryOptions<D, Error, D, any>

export interface LayerInstance<P = unknown> {
  id: string
  type: string
  source: LayerSource
  params: P
  visible: boolean
  opacity?: number
}

export type LayerState<D> =
  | { kind: "ready"; data: D }
  | { kind: "state"; text: string; code?: string }
  | { kind: "pending" }

export interface LoadContext {
  projectId: string
  version: string | undefined
}

export interface BuildContext {
  isDark: boolean
  time: string | null
  selection: ReadonlySet<string>
}

export interface BuiltLayer {
  scene: Scene
  bounds: Bounds | null
  legend: LayerLegend | null
  defaultOpacity: number
  hover(pick: ScenePick): LayerHover | null
}

export interface LayerType<P, D> {
  id: string
  label: string
  source: z.ZodType<LayerSource>
  /** Strict; `params.parse({})` yields the defaults. */
  params: z.ZodType<P>
  load(source: LayerSource, params: P, ctx: LoadContext): QueryOptions<D>
  build(data: D, params: P, ctx: BuildContext): BuiltLayer
  /** Default: pan picks the stack, lasso picks nothing. */
  pickMode?(interaction: "pan" | "lasso"): PickMode
  /** ISO timestamps. */
  timeAxis?(data: D, params: P): readonly string[] | null
  Controls?: ComponentType<{ params: P; onParams(next: P): void }>
  Inspector?: ComponentType<{ data: D; params: P; selection: ReadonlySet<string> }>
}

export interface LayerRegistry {
  get(type: string): LayerType<unknown, unknown>
  defaults(type: string): unknown
  parse(raw: unknown): LayerInstance
  instanceSchema: z.ZodType<LayerInstance>
  jsonSchema(): object
}
