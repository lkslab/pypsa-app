/**
 * The zoom the map hook publishes: quantized to 0.1 steps, coalesced to at
 * most one update per animation frame, and both maplibre listeners plus any
 * pending frame gone after unmount. Runs against a fake maplibre whose
 * handler registry the tests inspect directly, with requestAnimationFrame
 * stubbed so frames flush by hand.
 */
import type { ReactElement } from "react"
import { act, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { VERSION } from "@/test/query-harness"
import type { MapGeoResponse } from "@/lib/api/client"
import { useMaplibre, useOverlayProps } from "./use-maplibre"

const fake = vi.hoisted(() => {
  const handlers = new Map<string, Set<() => void>>()
  return {
    handlers,
    zoom: 4,
    fits: 0,
    calls: [] as string[],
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
    dragPan = { enable: () => {}, disable: () => {} }
    on(event: string, fn: () => void) {
      fake.on(event, fn)
      return this
    }
    off(event: string, fn: () => void) {
      fake.off(event, fn)
      return this
    }
    addControl() {
      return this
    }
    setStyle() {
      return this
    }
    resize() {
      fake.calls.push("resize")
      return this
    }
    remove() {}
    fitBounds() {
      fake.fits += 1
      fake.calls.push("fit")
      return this
    }
    getZoom() {
      return fake.zoom
    }
    getBounds() {
      return { toArray: () => [[-180, -90], [180, 90]] }
    }
  }
  return { Map: FakeMap, setWorkerUrl: () => {} }
})

const overlays = vi.hoisted(() => [] as { pushed: unknown[][] }[])

vi.mock("@deck.gl/mapbox", () => ({
  MapboxOverlay: class {
    pushed: unknown[][] = []
    constructor() {
      overlays.push(this as never)
    }
    setProps(p: { layers?: unknown[] }) {
      if (p.layers) this.pushed.push(p.layers)
    }
  },
}))

let frames: Map<number, FrameRequestCallback>
let nextFrame: number

function flushFrames(): void {
  const pending = [...frames.values()]
  frames.clear()
  for (const cb of pending) cb(0)
}

const zoomLog: number[] = []

function Probe(): ReactElement {
  const map = useMaplibre({ version: VERSION, style: "https://tiles.test/style.json", mode: "pan", geo: undefined })
  zoomLog.push(map.zoom)
  return <div ref={map.containerRef} />
}

/** The sequence of distinct zoom values renders saw, collapsing re-renders that kept the value. */
const published = (): number[] => zoomLog.filter((z, i) => i === 0 || z !== zoomLog[i - 1])

beforeEach(() => {
  fake.handlers.clear()
  fake.zoom = 4
  fake.fits = 0
  fake.calls.length = 0
  zoomLog.length = 0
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

describe("useMaplibre zoom publishing", () => {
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

describe("useMaplibre first fit", () => {
  const geo = {
    locations: { name: ["A", "B"], bus: ["A", "B"], x: [0, 10], y: [0, 5], country: [null, null], v_nom: [null, null] },
  } as unknown as MapGeoResponse

  function FitProbe(): ReactElement {
    const map = useMaplibre({ version: VERSION, style: "https://tiles.test/style.json", mode: "pan", geo })
    return <div ref={map.containerRef} data-testid="c" />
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
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => size)
    const height = vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => size)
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
      act(() => notify())
      expect(fake.fits).toBe(1)
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })
})

describe("useOverlayProps", () => {
  it("hands a recreated overlay fresh layer instances, the same ones otherwise", () => {
    const layer = { clone: () => ({ cloned: true }) }
    const noop = () => {}
    function OverlayProbe({ version }: { version: typeof VERSION }): ReactElement {
      const map = useMaplibre({ version, style: "https://tiles.test/style.json", mode: "pan", geo: undefined })
      // a fresh array per render, as the real glyph layers are, over the same memoized instance
      useOverlayProps(map, [layer] as never, noop, noop)
      return <div ref={map.containerRef} />
    }
    overlays.length = 0
    const { rerender } = render(<OverlayProbe version={VERSION} />)
    const first = overlays[0]
    expect(first.pushed.at(-1)?.[0]).toBe(layer)
    rerender(<OverlayProbe version={{ ...VERSION }} />)
    const second = overlays[1]
    expect(second.pushed.at(-1)?.[0]).not.toBe(layer)
    expect(second.pushed.at(-1)?.[0]).toEqual({ cloned: true })
  })
})
