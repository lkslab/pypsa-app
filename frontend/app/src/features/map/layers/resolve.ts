/** Turns layer instances and their load states into engine groups, bounds and routed hover. */
import {
  unionBounds,
  type Bounds,
  type Scene,
  type SceneGroup,
  type ScenePick,
} from "@/components/map"
import type { BuildContext, BuiltLayer, LayerInstance, LayerRegistry, LayerState } from "./contract"
import { withOpacity } from "./opacity"
import type { LayerHover } from "./presentation"

export interface ResolvedLayer {
  instance: LayerInstance
  built: BuiltLayer | null
  state: LayerState<unknown>
  opacity: number
  timeAxis: readonly string[] | null
}

const PENDING: LayerState<unknown> = { kind: "pending" }

interface Cached {
  type: unknown
  params: unknown
  isDark: boolean
  time: string | null
  selection: ReadonlySet<string>
  built: BuiltLayer
  alpha: number
  scene: Scene
}

/** Cached per payload and instance id, so an opacity change only re-applies alpha. */
const cache = new WeakMap<object, Map<string, Cached>>()

function buildCached(
  type: ReturnType<LayerRegistry["get"]>,
  instance: LayerInstance,
  data: unknown,
  buildCtx: BuildContext,
  opacityOf: (built: BuiltLayer) => number,
): { built: BuiltLayer; opacity: number; scene: Scene } {
  const hit =
    typeof data === "object" && data !== null ? (cache.get(data)?.get(instance.id) ?? null) : null
  if (
    hit &&
    hit.type === type &&
    hit.params === instance.params &&
    hit.isDark === buildCtx.isDark &&
    hit.time === buildCtx.time &&
    hit.selection === buildCtx.selection
  ) {
    const opacity = opacityOf(hit.built)
    if (opacity !== hit.alpha) {
      hit.alpha = opacity
      hit.scene = withOpacity(hit.built.scene, opacity)
    }
    return { built: hit.built, opacity, scene: hit.scene }
  }
  const built = type.build(data, instance.params, buildCtx)
  const opacity = opacityOf(built)
  const scene = withOpacity(built.scene, opacity)
  if (typeof data === "object" && data !== null) {
    const perData = cache.get(data) ?? new Map<string, Cached>()
    perData.set(instance.id, {
      type,
      params: instance.params,
      isDark: buildCtx.isDark,
      time: buildCtx.time,
      selection: buildCtx.selection,
      built,
      alpha: opacity,
      scene,
    })
    cache.set(data, perData)
  }
  return { built, opacity, scene }
}

/** `instances` are bottom-first; the groups come out in the same order. */
export function resolveLayers(
  registry: LayerRegistry,
  instances: LayerInstance[],
  states: Record<string, LayerState<unknown>>,
  ctx: BuildContext & { interaction: "pan" | "lasso" },
): { layers: ResolvedLayer[]; groups: SceneGroup[]; bounds: Bounds | null } {
  const { interaction, ...buildCtx } = ctx
  const groups: SceneGroup[] = []
  const visibleBounds: Bounds[] = []

  const layers = instances.map((instance): ResolvedLayer => {
    const type = registry.get(instance.type)
    const state = states[instance.id] ?? PENDING
    if (state.kind !== "ready") {
      return { instance, built: null, state, opacity: instance.opacity ?? 1, timeAxis: null }
    }
    const timeAxis = type.timeAxis?.(state.data, instance.params) ?? null
    const { built, opacity, scene } = buildCached(
      type,
      instance,
      state.data,
      buildCtx,
      (b) => instance.opacity ?? b.defaultOpacity,
    )
    if (instance.visible) {
      groups.push({
        id: instance.id,
        scene,
        pick: type.pickMode?.(interaction) ?? (interaction === "pan" ? "stack" : "none"),
      })
      if (built.bounds) visibleBounds.push(built.bounds)
    }
    return { instance, built, state, opacity, timeAxis }
  })

  return { layers, groups, bounds: unionBounds(visibleBounds) }
}

/** One hover per layer with a hit, in pick order (topmost first). */
export function routeHover(
  layers: ResolvedLayer[],
  picks: ScenePick[],
): { id: string; hover: LayerHover }[] {
  const byId = new Map(layers.map((layer) => [layer.instance.id, layer]))
  const seen = new Set<string>()
  const out: { id: string; hover: LayerHover }[] = []
  for (const pick of picks) {
    const { layer: id, ...bare } = pick
    if (id === undefined) throw new Error("A pick without a layer cannot be routed")
    if (seen.has(id)) continue
    const hover = byId.get(id)?.built?.hover(bare as ScenePick)
    if (!hover) continue
    seen.add(id)
    out.push({ id, hover })
  }
  return out
}
