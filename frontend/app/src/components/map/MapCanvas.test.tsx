/** The engine surface over a stateful fake maplibre and a fake deck overlay. */
import { Activity } from "react"
import { act, fireEvent, render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { MapCanvas, type MapCanvasHandle } from "./MapCanvas"
import type { Scene, ScenePoint, SceneGroup, Viewport } from "./scene"

const fake = vi.hoisted(() => {
  const handlers = new Map<string, Set<() => void>>()
  return {
    handlers,
    zoom: 2,
    center: { lng: 0, lat: 0 },
    fits: 0,
    jumps: [] as { center: [number, number]; zoom: number }[],
    flights: [] as unknown[],
    overlayProps: {} as Record<string, unknown>,
    multiPickCalls: [] as unknown[],
    multiPickResult: [] as unknown[],
    webgl2: true,
    styleLayers: [] as { id: string; type: string }[],
    emit(event: string) {
      for (const fn of [...(handlers.get(event) ?? [])]) fn()
    },
  }
})

vi.mock("maplibre-gl", () => {
  class FakeMap {
    dragPan = { enable: () => {}, disable: () => {} }
    on(event: string, fn: () => void) {
      const set = fake.handlers.get(event) ?? new Set<() => void>()
      set.add(fn)
      fake.handlers.set(event, set)
      return this
    }
    triggerRepaint() {}
    once(event: string, fn: () => void) {
      const wrapper = () => {
        this.off(event, wrapper)
        fn()
      }
      return this.on(event, wrapper)
    }
    off(event: string, fn: () => void) {
      fake.handlers.get(event)?.delete(fn)
      return this
    }
    addControl() {
      return this
    }
    setStyle() {
      return this
    }
    // Like maplibre, a resize ends in a synchronous moveend at the unchanged camera.
    resize() {
      fake.emit("moveend")
      return this
    }
    remove() {}
    fitBounds([[west, south], [east, north]]: [[number, number], [number, number]]) {
      fake.fits += 1
      fake.center = { lng: (west + east) / 2, lat: (south + north) / 2 }
      fake.zoom = 4
      fake.emit("moveend")
      return this
    }
    jumpTo(options: { center: [number, number]; zoom: number }) {
      fake.jumps.push(options)
      fake.center = { lng: options.center[0], lat: options.center[1] }
      fake.zoom = options.zoom
      fake.emit("moveend")
      return this
    }
    flyTo(options: unknown) {
      fake.flights.push(options)
      return this
    }
    getStyle() {
      return { layers: fake.styleLayers }
    }
    isStyleLoaded() {
      return false
    }
    getZoom() {
      return fake.zoom
    }
    getCenter() {
      return fake.center
    }
    getBounds() {
      return {
        toArray: () => [
          [-180, -90],
          [180, 90],
        ],
      }
    }
    unproject([x, y]: [number, number]) {
      return { lng: x / 10, lat: y / 10 }
    }
  }
  return { Map: FakeMap, setWorkerUrl: () => {} }
})

vi.mock("@deck.gl/mapbox", () => {
  class FakeMapboxOverlay {
    setProps(props: Record<string, unknown>) {
      fake.overlayProps = props
    }
    pickMultipleObjects(opts: unknown) {
      fake.multiPickCalls.push(opts)
      return fake.multiPickResult
    }
  }
  return { MapboxOverlay: FakeMapboxOverlay }
})

vi.mock("./webgl", () => ({ webgl2Available: () => fake.webgl2 }))

// jsdom has no ImageData; the raster layers only wrap the pixels in one.
vi.stubGlobal(
  "ImageData",
  class {
    data: Uint8ClampedArray
    width: number
    height: number
    constructor(data: Uint8ClampedArray, width: number, height: number) {
      this.data = data
      this.width = width
      this.height = height
    }
  },
)

const EMPTY: Scene = {
  points: [],
  lines: [],
  rasters: [],
  shapes: [],
  hidden: new Set(),
}
const POINT: ScenePoint = {
  id: "p",
  position: [1, 2],
  radiusPx: 5,
  fill: [1, 2, 3],
  wedges: [],
  alpha: 1,
  ring: false,
}
const FIT = { west: 0, south: 0, east: 10, north: 5 }
const WORLD = { west: -180, south: -90, east: 180, north: 90 }
const URLS = {
  light: "https://tiles.test/light.json",
  dark: "https://tiles.test/dark.json",
}

type Props = Parameters<typeof MapCanvas>[0]
type Overrides = Partial<Omit<Props, "scene" | "groups">> & {
  scene?: Scene
  groups?: SceneGroup[]
}

/** `scene` and `groups` are exclusive, so whichever the caller sets last replaces the other. */
const merge = (base: Partial<Props>, next: Overrides): Props => {
  const merged = { ...base, ...next } as Record<string, unknown>
  if (next.groups) delete merged.scene
  else if (next.scene) delete merged.groups
  return merged as unknown as Props
}

const group = (id: string, pick: SceneGroup["pick"], scene: Partial<Scene> = {}): SceneGroup => ({
  id,
  pick,
  scene: { ...EMPTY, ...scene },
})

const deckIds = (): string[] => (fake.overlayProps.layers as { id: string }[]).map((l) => l.id)

function canvas(overrides: Overrides = {}) {
  const handlers = {
    onPick: vi.fn(),
    onHover: vi.fn(),
    onLasso: vi.fn(),
    onViewport: vi.fn(),
  }
  const props: Partial<Props> = {
    scene: EMPTY,
    viewport: null,
    fitBounds: FIT,
    styleUrls: URLS,
    mode: "pan" as const,
    ...handlers,
  }
  let current = merge(props, overrides)
  const tree = (mode: "visible" | "hidden") => (
    <Activity mode={mode}>
      <MapCanvas {...current} />
    </Activity>
  )
  const view = render(tree("visible"))
  const rerender = (next: Overrides) => {
    current = merge(current, next)
    view.rerender(tree("visible"))
  }
  /** Hide and show the pane, so the host builds a new map at maplibre's default camera. */
  const recreate = () => {
    view.rerender(tree("hidden"))
    view.rerender(tree("visible"))
  }
  return { ...view, ...handlers, rerender, recreate }
}

const click = (object: unknown, layer: string | null, shift = false) =>
  act(() => {
    const onClick = fake.overlayProps.onClick as (info: unknown, event: unknown) => void
    onClick(
      { object, layer: layer ? { id: layer } : null, x: 1, y: 2 },
      { srcEvent: { shiftKey: shift } },
    )
  })

beforeEach(() => {
  fake.handlers.clear()
  fake.zoom = 2
  fake.center = { lng: 0, lat: 0 }
  fake.fits = 0
  fake.jumps.length = 0
  fake.flights.length = 0
  fake.overlayProps = {}
  fake.multiPickCalls.length = 0
  fake.multiPickResult = []
  fake.webgl2 = true
  fake.styleLayers = []
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => 400)
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => 300)
})

describe("MapCanvas viewport", () => {
  it("calls onViewport once after the first fit", () => {
    const { onViewport } = canvas()
    expect(fake.fits).toBe(1)
    expect(onViewport).toHaveBeenCalledTimes(1)
    expect(onViewport).toHaveBeenCalledWith({ center: [5, 2.5], zoom: 4 }, WORLD)
  })

  it("reports no camera before the first fit, so the caller's echo cannot cancel it", () => {
    const { onViewport, rerender } = canvas({ fitBounds: null })
    act(() => fake.emit("moveend"))
    expect(onViewport).not.toHaveBeenCalled()
    rerender({ fitBounds: FIT })
    expect(fake.fits).toBe(1)
    expect(onViewport).toHaveBeenCalledTimes(1)
    expect(onViewport).toHaveBeenCalledWith({ center: [5, 2.5], zoom: 4 }, WORLD)
  })

  it("ignores a viewport prop equal to the reported one and jumps to any other", () => {
    const { onViewport, rerender } = canvas()
    const reported = onViewport.mock.calls[0][0] as Viewport
    rerender({
      viewport: { center: [...reported.center], zoom: reported.zoom },
    })
    expect(fake.jumps).toEqual([])
    rerender({ viewport: { center: [1, 1], zoom: 3 } })
    expect(fake.jumps).toEqual([{ center: [1, 1], zoom: 3 }])
    expect(onViewport).toHaveBeenLastCalledWith({ center: [1, 1], zoom: 3 }, WORLD)
  })

  it("restores a viewport given at mount instead of fitting", () => {
    const { onViewport } = canvas({ viewport: { center: [7, 7], zoom: 5 } })
    expect(fake.fits).toBe(0)
    expect(fake.jumps).toEqual([{ center: [7, 7], zoom: 5 }])
    expect(onViewport).toHaveBeenCalledTimes(1)
  })

  it("jumps a recreated map back to the caller's viewport", () => {
    const { onViewport, rerender, recreate } = canvas()
    const reported = onViewport.mock.calls[0][0] as Viewport
    rerender({ viewport: reported })
    expect(fake.jumps).toEqual([])
    recreate()
    expect(fake.fits).toBe(1)
    expect(fake.jumps).toEqual([{ center: reported.center, zoom: reported.zoom }])
    expect(onViewport).toHaveBeenLastCalledWith(reported, WORLD)
  })

  it("fits a recreated map again while the caller holds no viewport", () => {
    const { recreate } = canvas()
    recreate()
    expect(fake.fits).toBe(2)
    expect(fake.jumps).toEqual([])
  })

  it("hands a recreated map freshly built layers", () => {
    const { recreate } = canvas()
    const before = fake.overlayProps.layers as unknown[]
    expect(before.length).toBeGreaterThan(0)
    recreate()
    const after = fake.overlayProps.layers as unknown[]
    expect(after).toHaveLength(before.length)
    for (const [i, layer] of after.entries()) expect(layer).not.toBe(before[i])
  })

  it("exposes fit and flyTo through the handle", () => {
    const handle: { current: MapCanvasHandle | null } = { current: null }
    canvas({ handleRef: handle })
    act(() => handle.current!.fit())
    expect(fake.fits).toBe(2)
    act(() => handle.current!.flyTo([3, 4], 9))
    expect(fake.flights).toEqual([{ center: [3, 4], zoom: 9 }])
  })
})

describe("MapCanvas picks", () => {
  it("forwards onPick(null) on an empty click, with the shift modifier", () => {
    const { onPick } = canvas()
    click(null, null, true)
    expect(onPick).toHaveBeenCalledWith(null, { shift: true })
  })

  it("resolves the picked row's scene id by layer", () => {
    const { onPick } = canvas()
    click({ id: "b1" }, "pies")
    expect(onPick).toHaveBeenLastCalledWith({ kind: "point", id: "b1" }, { shift: false })
    click({ id: "l1" }, "edges")
    expect(onPick).toHaveBeenLastCalledWith({ kind: "line", id: "l1" }, { shift: false })
  })

  it("resolves a raster hover to a cell and a shapes hover to a shape", () => {
    const { onHover } = canvas({
      scene: {
        ...EMPTY,
        rasters: [
          {
            id: "r1",
            bounds: FIT,
            width: 4,
            height: 4,
            pixels: new Uint8ClampedArray(64),
            alpha: 1,
          },
        ],
        shapes: [
          {
            id: "7",
            geometry: { type: "Polygon", coordinates: [] },
            fill: null,
            stroke: null,
            widthPx: 1,
            radiusPx: 1,
            alpha: 1,
          },
        ],
      },
    })
    const onHoverProp = fake.overlayProps.onHover as (info: unknown) => void
    act(() =>
      onHoverProp({
        object: null,
        layer: { id: "raster:r1" },
        bitmap: { pixel: [2, 3] },
        x: 5,
        y: 6,
      }),
    )
    expect(onHover).toHaveBeenLastCalledWith({
      pick: { kind: "cell", id: "r1", column: 2, row: 3 },
      picks: [{ kind: "cell", id: "r1", column: 2, row: 3 }],
      x: 5,
      y: 6,
    })
    act(() =>
      onHoverProp({
        object: { properties: { id: "7" } },
        layer: { id: "shapes" },
        x: 1,
        y: 2,
      }),
    )
    expect(onHover).toHaveBeenLastCalledWith({
      pick: { kind: "shape", id: "7" },
      picks: [{ kind: "shape", id: "7" }],
      x: 1,
      y: 2,
    })
    act(() => onHoverProp({ object: null, layer: { id: "raster:r1" }, x: 1, y: 2 }))
    expect(onHover).toHaveBeenLastCalledWith(null)
  })

  it("reports a hover with its surface offset and null when the pointer leaves", () => {
    const { onHover } = canvas()
    const onHoverProp = fake.overlayProps.onHover as (info: unknown) => void
    act(() =>
      onHoverProp({
        object: { id: "l1" },
        layer: { id: "flows" },
        x: 11,
        y: 22,
      }),
    )
    expect(onHover).toHaveBeenLastCalledWith({
      pick: { kind: "line", id: "l1" },
      picks: [{ kind: "line", id: "l1" }],
      x: 11,
      y: 22,
    })
    act(() => onHoverProp({ object: null, layer: null, x: 0, y: 0 }))
    expect(onHover).toHaveBeenLastCalledWith(null)
  })
})

describe("MapCanvas interleaving", () => {
  it("clones every layer with the host's beforeId when interleaved", () => {
    fake.styleLayers = [{ id: "place", type: "symbol" }]
    canvas({ interleaved: true, scene: { ...EMPTY, points: [POINT] } })
    act(() => fake.emit("style.load"))
    const layers = fake.overlayProps.layers as {
      props: { beforeId?: string }
    }[]
    expect(layers.length).toBeGreaterThan(0)
    for (const l of layers) expect(l.props.beforeId).toBe("place")
  })

  it("draws interleaved layers without depth testing", () => {
    canvas({ interleaved: true, scene: { ...EMPTY, points: [POINT] } })
    const layers = fake.overlayProps.layers as {
      props: { parameters?: unknown }
    }[]
    expect(layers.length).toBeGreaterThan(0)
    for (const l of layers)
      expect(l.props.parameters).toMatchObject({
        depthCompare: "always",
        depthWriteEnabled: false,
      })
  })

  it("leaves layers untouched when not interleaved", () => {
    canvas({ scene: { ...EMPTY, points: [POINT] } })
    act(() => fake.emit("style.load"))
    const layers = fake.overlayProps.layers as {
      props: { beforeId?: string; parameters?: unknown }
    }[]
    for (const l of layers) expect(l.props.beforeId).toBeUndefined()
    for (const l of layers) expect(l.props.parameters).not.toHaveProperty("depthCompare")
  })
})

describe("MapCanvas groups", () => {
  const SQUARE = { type: "Polygon", coordinates: [] }
  const shape = (id: string) => ({
    id,
    geometry: SQUARE,
    fill: [1, 2, 3] as [number, number, number],
    stroke: null,
    widthPx: 1,
    radiusPx: 1,
    alpha: 1,
  })
  const raster = (id: string) => ({
    id,
    bounds: FIT,
    width: 1,
    height: 1,
    pixels: new Uint8ClampedArray(4),
    alpha: 1,
  })
  const hover = (info: unknown) =>
    act(() => (fake.overlayProps.onHover as (info: unknown) => void)(info))

  it("keeps the bare deck ids for the scene form", () => {
    canvas({ scene: { ...EMPTY, rasters: [raster("r")], points: [POINT] } })
    expect(deckIds()).toEqual(["raster:r", "shapes", "edges", "dots", "flows", "pies", "selected"])
  })

  it("separates groups whose primitives share an id", () => {
    canvas({
      groups: [
        group("a", "top", { shapes: [shape("x")] }),
        group("b", "top", { shapes: [shape("x")] }),
      ],
    })
    const ids = deckIds()
    expect(new Set(ids).size).toBe(ids.length)
    expect(ids).toContain("a/shapes")
    expect(ids).toContain("b/shapes")
  })

  it("draws a group listed later after one listed earlier, each group's kinds in order", () => {
    canvas({
      groups: [
        group("shapes", "top", { shapes: [shape("s")] }),
        group("img", "top", { rasters: [raster("r")] }),
      ],
    })
    expect(deckIds()).toEqual([
      "shapes/shapes",
      "shapes/edges",
      "shapes/dots",
      "shapes/flows",
      "shapes/pies",
      "shapes/selected",
      "img/raster:r",
      "img/shapes",
      "img/edges",
      "img/dots",
      "img/flows",
      "img/pies",
      "img/selected",
    ])
  })

  it("returns a raster pick's bare id plus its group", () => {
    const { onPick } = canvas({
      groups: [group("img", "top", { rasters: [raster("r")] })],
    })
    act(() =>
      (fake.overlayProps.onClick as (i: unknown, e: unknown) => void)(
        {
          layer: { id: "img/raster:r" },
          bitmap: { pixel: [2, 3] },
          object: null,
          x: 1,
          y: 2,
        },
        { srcEvent: { shiftKey: false } },
      ),
    )
    expect(onPick).toHaveBeenCalledWith(
      { kind: "cell", id: "r", column: 2, row: 3, layer: "img" },
      { shift: false },
    )
  })

  it("returns a shape pick's bare id plus its group", () => {
    const { onPick } = canvas({
      groups: [group("g", "top", { shapes: [shape("7")] })],
    })
    click({ properties: { id: "7" } }, "g/shapes")
    expect(onPick).toHaveBeenCalledWith({ kind: "shape", id: "7", layer: "g" }, { shift: false })
  })

  it("does not resolve a layer id it did not build", () => {
    const { onPick } = canvas({ groups: [group("g", "top")] })
    click({ id: "p" }, "g/pies/extra")
    expect(onPick).toHaveBeenCalledWith(null, { shift: false })
  })

  it("hovers a single pick when no group stacks", () => {
    const { onHover } = canvas({
      groups: [group("g", "top", { shapes: [shape("7")] })],
    })
    hover({
      object: { properties: { id: "7" } },
      layer: { id: "g/shapes" },
      x: 1,
      y: 2,
    })
    expect(fake.multiPickCalls).toEqual([])
    const pick = { kind: "shape", id: "7", layer: "g" }
    expect(onHover).toHaveBeenLastCalledWith({
      pick,
      picks: [pick],
      x: 1,
      y: 2,
    })
  })

  it("stacks stack groups under the topmost pick, topmost first, and drops top groups below it", () => {
    const { onHover } = canvas({
      groups: [
        group("under", "top", { shapes: [shape("u")] }),
        group("mid", "stack", { shapes: [shape("m")] }),
        group("low", "stack", { shapes: [shape("l")] }),
        group("over", "top", { shapes: [shape("o")] }),
      ],
    })
    const at = (g: string, id: string) => ({
      layer: { id: `${g}/shapes` },
      object: { properties: { id } },
    })
    fake.multiPickResult = [at("over", "o"), at("mid", "m"), at("under", "u"), at("low", "l")]
    hover({ ...at("over", "o"), x: 5, y: 6 })
    expect(fake.multiPickCalls).toEqual([{ x: 5, y: 6, radius: 2 }])
    const picks = [
      { kind: "shape", id: "o", layer: "over" },
      { kind: "shape", id: "m", layer: "mid" },
      { kind: "shape", id: "l", layer: "low" },
    ]
    expect(onHover).toHaveBeenLastCalledWith({
      pick: picks[0],
      picks,
      x: 5,
      y: 6,
    })
    fake.multiPickResult = []
    hover({ ...at("over", "o"), x: 5, y: 6 })
    expect(onHover).toHaveBeenLastCalledWith(null)
  })

  it("makes a none group's layers unpickable", () => {
    canvas({
      groups: [group("g", "none", { shapes: [shape("s")], points: [POINT] })],
    })
    const layers = fake.overlayProps.layers as {
      props: { pickable: boolean }
    }[]
    expect(layers.length).toBeGreaterThan(0)
    for (const l of layers) expect(l.props.pickable).toBe(false)
  })

  it("throws on a duplicate group id and on one containing a slash", () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => canvas({ groups: [group("a", "top"), group("a", "top")] })).toThrow(/duplicate/i)
    expect(() => canvas({ groups: [group("a/b", "top")] })).toThrow(/\//)
    quiet.mockRestore()
  })

  it("rejects an empty group id in the groups form", () => {
    const quiet = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => canvas({ groups: [group("", "top")] })).toThrow(/empty/i)
    quiet.mockRestore()
  })

  it("rebuilds only the glyph layers on a zoom change and the base layers per changed group", () => {
    const a = group("a", "top", { shapes: [shape("s")] })
    const b = group("b", "top", { shapes: [shape("t")] })
    const { rerender } = canvas({ groups: [a, b] })
    const first = fake.overlayProps.layers as { id: string }[]
    const byId = (layers: { id: string }[], id: string) => layers.find((l) => l.id === id)
    const b2 = { ...b, scene: { ...b.scene, shapes: [shape("t")] } }
    rerender({ groups: [a, b2] })
    const second = fake.overlayProps.layers as { id: string }[]
    expect(byId(second, "a/shapes")).toBe(byId(first, "a/shapes"))
    expect(byId(second, "b/shapes")).not.toBe(byId(first, "b/shapes"))
  })
})

describe("MapCanvas lasso", () => {
  it("unprojects the drawn polygon and reports it with the shift modifier", () => {
    const { container, onLasso } = canvas({ mode: "lasso" })
    const svg = container.querySelector("svg")!
    fireEvent.pointerDown(svg, { pointerId: 1, clientX: 10, clientY: 20 })
    fireEvent.pointerMove(svg, { pointerId: 1, clientX: 30, clientY: 20 })
    fireEvent.pointerMove(svg, { pointerId: 1, clientX: 30, clientY: 40 })
    expect(container.querySelector("polyline")?.getAttribute("points")).toBe("10,20 30,20 30,40")
    fireEvent.pointerUp(svg, {
      pointerId: 1,
      clientX: 30,
      clientY: 40,
      shiftKey: true,
    })
    expect(onLasso).toHaveBeenCalledWith(
      [
        [1, 2],
        [3, 2],
        [3, 4],
      ],
      { shift: true },
    )
    expect(container.querySelector("polyline")).toBeNull()
  })

  it("draws no lasso surface in pan mode", () => {
    const { container } = canvas()
    expect(container.querySelector("svg")).toBeNull()
  })
})

describe("MapCanvas without WebGL2", () => {
  it("shows the notice in the map's place, keeps the children and draws no lasso", () => {
    fake.webgl2 = false
    const { container, getByText } = canvas({
      mode: "lasso",
      children: <div>legend</div>,
    })
    expect(getByText(/needs WebGL2/)).toBeTruthy()
    expect(getByText("legend")).toBeTruthy()
    expect(container.querySelector("svg")).toBeNull()
  })
})

describe("MapCanvas readiness", () => {
  const idleOf = (container: HTMLElement) =>
    container.firstElementChild!.getAttribute("data-map-idle")

  it("is false until maplibre goes idle, and false again after a layer change", () => {
    const { container, rerender } = canvas()
    expect(idleOf(container)).toBe("false")
    act(() => fake.emit("idle"))
    expect(idleOf(container)).toBe("true")
    rerender({ scene: { ...EMPTY, points: [POINT] } })
    expect(idleOf(container)).toBe("false")
    act(() => fake.emit("idle"))
    expect(idleOf(container)).toBe("true")
  })

  it("is false again after the style reloads", () => {
    const { container, rerender } = canvas()
    act(() => fake.emit("idle"))
    rerender({
      styleUrls: { ...URLS, light: "https://tiles.test/other.json" },
    })
    expect(idleOf(container)).toBe("false")
    act(() => fake.emit("idle"))
    expect(idleOf(container)).toBe("true")
  })

  it("stays false without WebGL2", () => {
    fake.webgl2 = false
    const { container } = canvas()
    act(() => fake.emit("idle"))
    expect(idleOf(container)).toBe("false")
  })
})
