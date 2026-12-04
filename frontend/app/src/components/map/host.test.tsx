/**
 * The engine host over a fake maplibre whose handler registry the tests
 * inspect directly: the worker url registered from the init effect, the
 * zoom it publishes (quantized to 0.1 steps, coalesced to at most one
 * update per animation frame, both listeners plus any pending frame gone
 * after unmount), the viewport and bounds it reports on moveend, the first
 * fit once the container has a size (again for a recreated map, which
 * also bumps the generation), and drag-pan following the mode.
 */
import { Activity, type ReactElement } from "react"
import { act, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useMapHost, type MapHost } from "./host"
import type { Bounds } from "./scene"

const fake = vi.hoisted(() => {
  const handlers = new Map<string, Set<() => void>>()
  return {
    handlers,
    zoom: 4,
    center: { lng: 0, lat: 0 },
    fits: 0,
    fitOptions: [] as unknown[],
    calls: [] as string[],
    workerUrls: [] as string[],
    dragPan: [] as boolean[],
    constructed: 0,
    removed: 0,
    throwOnConstruct: false,
    webgl2: true,
    styleLayers: [] as { id: string; type: string }[],
    styleLoaded: false,
    overlayOptions: [] as unknown[],
    multiPickCalls: [] as unknown[],
    styles: [] as unknown[],
    styleOptions: [] as unknown[],
    /** Like maplibre, a diffed setStyle never fires style.load; only a full reload does. */
    reloads: 0,
    on(event: string, fn: () => void) {
      const set = handlers.get(event) ?? new Set<() => void>()
      set.add(fn)
      handlers.set(event, set)
    },
    off(event: string, fn: () => void) {
      handlers.get(event)?.delete(fn)
    },
    emit(event: string) {
      for (const fn of [...(handlers.get(event) ?? [])]) fn()
    },
  }
})

vi.mock("maplibre-gl", () => {
  class FakeMap {
    constructor() {
      fake.constructed += 1
      if (fake.throwOnConstruct) throw new Error("Failed to initialize WebGL")
    }
    dragPan = {
      enable: () => fake.dragPan.push(true),
      disable: () => fake.dragPan.push(false),
    }
    on(event: string, fn: () => void) {
      fake.on(event, fn)
      return this
    }
    triggerRepaint() {}
    once(event: string, fn: () => void) {
      const wrapper = () => {
        fake.off(event, wrapper)
        fn()
      }
      return this.on(event, wrapper)
    }
    off(event: string, fn: () => void) {
      fake.off(event, fn)
      return this
    }
    addControl() {
      return this
    }
    setStyle(style: unknown, options?: { diff?: boolean }) {
      fake.styles.push(style)
      fake.styleOptions.push(options)
      if (options?.diff === false) fake.reloads++
      return this
    }
    getStyle() {
      return { layers: fake.styleLayers }
    }
    isStyleLoaded() {
      return fake.styleLoaded
    }
    // Like maplibre, a resize and a zero-duration fit both end in a synchronous moveend.
    resize() {
      fake.calls.push("resize")
      fake.emit("moveend")
      return this
    }
    remove() {
      fake.removed += 1
    }
    fitBounds(
      [[west, south], [east, north]]: [[number, number], [number, number]],
      options?: unknown,
    ) {
      fake.fits += 1
      fake.fitOptions.push(options)
      fake.calls.push("fit")
      fake.center = { lng: (west + east) / 2, lat: (south + north) / 2 }
      fake.zoom = 4
      fake.emit("moveend")
      return this
    }
    flyTo() {
      return this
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
  }
  return {
    Map: FakeMap,
    setWorkerUrl: (url: string) => fake.workerUrls.push(url),
  }
})

vi.mock("@deck.gl/mapbox", () => {
  class FakeMapboxOverlay {
    constructor(options: unknown) {
      fake.overlayOptions.push(options)
    }
    pickMultipleObjects(opts: unknown) {
      fake.multiPickCalls.push(opts)
      return [{ index: 1 }]
    }
  }
  return { MapboxOverlay: FakeMapboxOverlay }
})

vi.mock("./webgl", () => ({ webgl2Available: () => fake.webgl2 }))

let frames: Map<number, FrameRequestCallback>
let nextFrame: number

function flushFrames(): void {
  const pending = [...frames.values()]
  frames.clear()
  for (const cb of pending) cb(0)
}

const zoomLog: number[] = []
const viewLog: MapHost["view"][] = []
const hostLog: MapHost[] = []

function Probe({
  mode = "pan",
  firstFit = true,
  interleaved,
  multiPick,
  style = "https://tiles.test/style.json",
}: {
  interleaved?: boolean
  multiPick?: boolean
  style?: string
  mode?: "pan" | "lasso"
  firstFit?: boolean
}): ReactElement {
  const host = useMapHost({
    style,
    mode,
    interleaved,
    multiPick,
    fitBounds: null,
    firstFit,
  })
  hostLog.push(host)
  zoomLog.push(host.zoom)
  viewLog.push(host.view)
  return <div ref={host.containerRef} />
}

/** The sequence of distinct zoom values renders saw, collapsing re-renders that kept the value. */
const published = (): number[] => zoomLog.filter((z, i) => i === 0 || z !== zoomLog[i - 1])

beforeEach(() => {
  fake.handlers.clear()
  fake.zoom = 4
  fake.center = { lng: 0, lat: 0 }
  fake.fits = 0
  fake.fitOptions.length = 0
  fake.calls.length = 0
  fake.workerUrls.length = 0
  fake.dragPan.length = 0
  fake.constructed = 0
  fake.removed = 0
  fake.throwOnConstruct = false
  fake.webgl2 = true
  fake.styleLayers = []
  fake.styleLoaded = false
  fake.overlayOptions.length = 0
  fake.multiPickCalls.length = 0
  fake.styles.length = 0
  fake.styleOptions.length = 0
  fake.reloads = 0
  hostLog.length = 0
  zoomLog.length = 0
  viewLog.length = 0
  frames = new Map()
  nextFrame = 1
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback): number => {
    const id = nextFrame++
    frames.set(id, cb)
    return id
  })
  vi.stubGlobal("cancelAnimationFrame", (id: number): void => {
    frames.delete(id)
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("useMapHost failure", () => {
  it("builds no map and reports the failure when the browser has no WebGL2", () => {
    fake.webgl2 = false
    render(<Probe />)
    const host = hostLog.at(-1)!
    expect(fake.constructed).toBe(0)
    expect(fake.workerUrls).toEqual([])
    expect(host.failure).toMatch(/WebGL2/)
    expect(host.ready).toBe(false)
    expect(host.mapRef.current).toBeNull()
  })

  it("catches a constructor throw and reports it instead of escaping", () => {
    fake.throwOnConstruct = true
    const logged = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => render(<Probe />)).not.toThrow()
    expect(logged).toHaveBeenCalledWith("Failed to build the map", expect.any(Error))
    logged.mockRestore()
    const host = hostLog.at(-1)!
    expect(fake.constructed).toBe(1)
    expect(host.failure).toMatch(/WebGL2/)
    expect(host.ready).toBe(false)
    expect(host.mapRef.current).toBeNull()
  })

  it("reports no failure for a map that builds", () => {
    render(<Probe />)
    const host = hostLog.at(-1)!
    expect(host.failure).toBeNull()
    expect(host.ready).toBe(true)
  })
})

describe("useMapHost worker", () => {
  it("registers the bundled worker url when a host mounts, not at import", () => {
    expect(fake.workerUrls).toEqual([])
    render(<Probe />)
    expect(fake.workerUrls).toHaveLength(1)
    expect(fake.workerUrls[0]).toContain("maplibre-gl-worker")
  })
})

describe("useMapHost zoom publishing", () => {
  it("coalesces a burst of move events into one quantized update, landing on the frame", () => {
    render(<Probe />)
    act(() => flushFrames())
    const before = published()
    act(() => {
      fake.zoom = 4.13
      fake.emit("move")
      fake.zoom = 4.27
      fake.emit("move")
      fake.zoom = 4.31
      fake.emit("move")
    })
    // nothing lands before the frame fires
    expect(published()).toEqual(before)
    act(() => flushFrames())
    const after = published()
    expect(after).toHaveLength(before.length + 1)
    expect(after.at(-1)).toBeCloseTo(4.3, 10)
  })

  it("publishes only multiples of 0.1", () => {
    render(<Probe />)
    act(() => {
      fake.zoom = 4.1337
      fake.emit("move")
    })
    act(() => flushFrames())
    for (const z of published()) {
      expect(Math.round(z * 10) / 10).toBeCloseTo(z, 10)
    }
    expect(published().at(-1)).toBeCloseTo(4.1, 10)
  })

  it("publishes nothing for a sub-step zoom change", () => {
    render(<Probe />)
    act(() => flushFrames())
    const before = published()
    act(() => {
      fake.zoom = 4.04 // rounds back to the current 4.0
      fake.emit("move")
    })
    act(() => flushFrames())
    expect(published()).toEqual(before)
  })

  it("removes both listeners and cancels a pending frame on unmount", () => {
    const { unmount } = render(<Probe />)
    act(() => {
      fake.zoom = 5
      fake.emit("move") // leaves a frame pending
    })
    unmount()
    expect(fake.handlers.get("move")?.size ?? 0).toBe(0)
    expect(fake.handlers.get("moveend")?.size ?? 0).toBe(0)
    expect(frames.size).toBe(0)
  })
})

describe("useMapHost view publishing", () => {
  it("reports nothing until the first moveend, then the quantized viewport with the bounds", () => {
    // A caller restoring its own camera wants every move, from the first.
    render(<Probe firstFit={false} />)
    expect(viewLog.at(-1)).toBeNull()
    act(() => {
      fake.center = { lng: 10.12345, lat: 50.98765 }
      fake.zoom = 6.26
      fake.emit("moveend")
    })
    expect(viewLog.at(-1)).toEqual({
      viewport: { center: [10.123, 50.988], zoom: 6.3 },
      bounds: { west: -180, south: -90, east: 180, north: 90 },
    })
  })
})

describe("useMapHost drag pan", () => {
  it("disables drag pan in lasso mode and enables it back in pan mode", () => {
    const { rerender } = render(<Probe mode="pan" />)
    expect(fake.dragPan.at(-1)).toBe(true)
    rerender(<Probe mode="lasso" />)
    expect(fake.dragPan.at(-1)).toBe(false)
    rerender(<Probe mode="pan" />)
    expect(fake.dragPan.at(-1)).toBe(true)
  })
})

describe("useMapHost first fit", () => {
  const fitBounds: Bounds = { west: 0, south: 0, east: 10, north: 5 }

  function FitProbe({
    firstFit = true,
    bounds = fitBounds,
  }: {
    firstFit?: boolean
    bounds?: Bounds | null
  }): ReactElement {
    const host = useMapHost({
      style: "https://tiles.test/style.json",
      mode: "pan",
      fitBounds: bounds,
      firstFit,
    })
    viewLog.push(host.view)
    return <div ref={host.containerRef} data-testid="c" />
  }

  it("waits for a sized container, then fits once on resize", () => {
    let notify: () => void = () => {}
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: () => void) {
          notify = cb
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    )
    let size = 0
    const width = vi
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockImplementation(() => size)
    const height = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockImplementation(() => size)
    try {
      render(<FitProbe />)
      expect(fake.fits).toBe(0)
      act(() => notify())
      expect(fake.fits).toBe(0)
      size = 400
      act(() => notify())
      expect(fake.fits).toBe(1)
      // the transform is synced to the container before the fit computes
      expect(fake.calls.indexOf("resize")).toBeLessThan(fake.calls.indexOf("fit"))
      // padded so the extreme points clear the overlays, and instant so its moveend is the first view
      expect(fake.fitOptions[0]).toEqual({ padding: 48, duration: 0 })
      act(() => notify())
      expect(fake.fits).toBe(1)
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })

  it("fits immediately for a container sized at mount, and again for a recreated map", () => {
    const width = vi
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockImplementation(() => 400)
    const height = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockImplementation(() => 300)
    const generations: number[] = []
    function GenProbe(): ReactElement {
      const host = useMapHost({
        style: "https://tiles.test/style.json",
        mode: "pan",
        fitBounds,
        firstFit: true,
      })
      generations.push(host.generation)
      return <div ref={host.containerRef} />
    }
    try {
      const { rerender } = render(
        <Activity mode="visible">
          <GenProbe />
        </Activity>,
      )
      expect(fake.fits).toBe(1)
      const first = generations.at(-1)!
      // A hidden pane closes the host's effects; showing it again builds a new map.
      rerender(
        <Activity mode="hidden">
          <GenProbe />
        </Activity>,
      )
      rerender(
        <Activity mode="visible">
          <GenProbe />
        </Activity>,
      )
      expect(generations.at(-1)).toBeGreaterThan(first)
      expect(fake.fits).toBe(2)
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })

  it("publishes no view before the first fit, and the fit's own camera as the first", () => {
    const width = vi
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockImplementation(() => 400)
    const height = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockImplementation(() => 300)
    try {
      const { rerender } = render(<FitProbe bounds={null} />)
      // A resize or a pan before the geo arrives lands at a camera the caller must not mistake for its own.
      act(() => {
        fake.center = { lng: 1, lat: 1 }
        fake.emit("moveend")
      })
      expect(viewLog.at(-1)).toBeNull()
      rerender(<FitProbe bounds={fitBounds} />)
      expect(fake.fits).toBe(1)
      expect(viewLog.at(-1)?.viewport).toEqual({ center: [5, 2.5], zoom: 4 })
      // Once fitted, every move publishes.
      act(() => {
        fake.center = { lng: 2, lat: 2 }
        fake.emit("moveend")
      })
      expect(viewLog.at(-1)?.viewport).toEqual({ center: [2, 2], zoom: 4 })
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })

  it("publishes nothing for a map that never gets bounds to fit", () => {
    const width = vi
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockImplementation(() => 400)
    const height = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockImplementation(() => 300)
    try {
      render(<FitProbe bounds={null} />)
      act(() => fake.emit("moveend"))
      expect(fake.fits).toBe(0)
      expect(viewLog.at(-1)).toBeNull()
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })

  it("skips the first fit while the caller holds a viewport of its own", () => {
    const width = vi
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockImplementation(() => 400)
    const height = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockImplementation(() => 300)
    try {
      render(<FitProbe firstFit={false} />)
      expect(fake.fits).toBe(0)
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })
})

describe("useMapHost interleaving", () => {
  const STYLE = [
    { id: "background", type: "background" },
    { id: "fill", type: "fill" },
    { id: "place", type: "symbol" },
    { id: "road_label", type: "symbol" },
  ]

  it("creates a non-interleaved overlay by default and keeps beforeId null", () => {
    fake.styleLayers = STYLE
    render(<Probe />)
    act(() => fake.emit("style.load"))
    expect(fake.overlayOptions).toEqual([expect.objectContaining({ interleaved: false })])
    expect(hostLog.at(-1)!.beforeId).toBeNull()
  })

  it("pickAll queries the overlay around the point and reads multiPick once", () => {
    const view = render(<Probe multiPick />)
    expect(hostLog.at(-1)!.multiPick).toBe(true)
    view.rerender(<Probe multiPick={false} />)
    expect(hostLog.at(-1)!.multiPick).toBe(true)
    expect(hostLog.at(-1)!.pickAll(4, 5)).toEqual([{ index: 1 }])
    expect(fake.multiPickCalls).toEqual([{ x: 4, y: 5, radius: 2 }])
  })

  it("pickAll is empty without an overlay and multiPick defaults off", () => {
    fake.webgl2 = false
    render(<Probe />)
    expect(hostLog.at(-1)!.multiPick).toBe(false)
    expect(hostLog.at(-1)!.pickAll(1, 2)).toEqual([])
  })

  it("resolves the first symbol layer after style.load", () => {
    fake.styleLayers = STYLE
    render(<Probe interleaved />)
    expect(fake.overlayOptions).toEqual([expect.objectContaining({ interleaved: true })])
    expect(hostLog.at(-1)!.beforeId).toBeNull()
    act(() => fake.emit("style.load"))
    expect(hostLog.at(-1)!.beforeId).toBe("place")
  })

  it("skips symbol layers that sit below geometry layers", () => {
    fake.styleLayers = [
      { id: "background", type: "background" },
      { id: "water_name", type: "symbol" },
      { id: "road", type: "line" },
      { id: "boundary", type: "line" },
      { id: "place", type: "symbol" },
    ]
    render(<Probe interleaved />)
    act(() => fake.emit("style.load"))
    expect(hostLog.at(-1)!.beforeId).toBe("place")
  })

  it("resolves at once when the style is already loaded", () => {
    fake.styleLayers = STYLE
    fake.styleLoaded = true
    render(<Probe interleaved />)
    expect(hostLog.at(-1)!.beforeId).toBe("place")
  })

  it("gives null for a style without symbol layers", () => {
    fake.styleLayers = [{ id: "background", type: "background" }]
    render(<Probe interleaved />)
    act(() => fake.emit("style.load"))
    expect(hostLog.at(-1)!.beforeId).toBeNull()
  })

  it("resets to null on a style change and re-resolves on the next style.load", () => {
    fake.styleLayers = STYLE
    const view = render(<Probe interleaved />)
    act(() => fake.emit("style.load"))
    expect(hostLog.at(-1)!.beforeId).toBe("place")
    fake.styleLayers = [{ id: "label2", type: "symbol" }]
    view.rerender(<Probe interleaved style="https://tiles.test/dark.json" />)
    expect(hostLog.at(-1)!.beforeId).toBeNull()
    // The interleaved map must force a full reload, or style.load never fires.
    expect(fake.styleOptions.at(-1)).toEqual({ diff: false })
    if (fake.reloads > 0) act(() => fake.emit("style.load"))
    expect(hostLog.at(-1)!.beforeId).toBe("label2")
  })

  it("leaves the diff default on for a non-interleaved map", () => {
    const view = render(<Probe />)
    view.rerender(<Probe style="https://tiles.test/dark.json" />)
    expect(fake.styleOptions.at(-1)).toBeUndefined()
  })
})
