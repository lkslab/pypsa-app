import "./animation-event"
import "@testing-library/jest-dom/vitest"
import { cleanup, configure } from "@testing-library/react"
import { afterEach, vi } from "vitest"
import { resetToasts, type ToastOptions } from "./toast-spy"

// A loaded CI runner runs the suite several times slower than a laptop, and
// the library's 1s default for `findBy*` and `waitFor` timed out there.
configure({ asyncUtilTimeout: 5000 })

// jsdom ships no matchMedia, and the theme store and several layout components
// ask for it the moment they load.
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
}

// Base UI's popups measure and observe their anchors; jsdom has neither API.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

Element.prototype.scrollIntoView ??= () => {}

// jsdom has no pointer capture; the map's lasso takes it on pointer down.
Element.prototype.setPointerCapture ??= () => {}
Element.prototype.releasePointerCapture ??= () => {}

// jsdom ships no ClipboardEvent constructor; `EditorView.pasteText` builds one itself
// when a test doesn't pass an event, so simulated paste tests need this stand-in.
if (typeof globalThis.ClipboardEvent === "undefined") {
  class FakeClipboardEvent extends Event {
    clipboardData: DataTransfer | null
    constructor(type: string, eventInitDict?: ClipboardEventInit) {
      super(type, eventInitDict)
      this.clipboardData = eventInitDict?.clipboardData ?? null
    }
  }
  globalThis.ClipboardEvent = FakeClipboardEvent as unknown as typeof ClipboardEvent
}

// jsdom has no WebGL2, so without this every mounted map shows the fallback notice.
vi.mock("@/components/map/webgl", () => ({ webgl2Available: () => true }))

// jsdom has no WebGL2 canvas, which both maplibre-gl and deck.gl's mapbox
// overlay require to construct. Every test that merely mounts a network tab,
// not testing the map itself, gets an inert stand-in instead of a
// GPUInitializationError.
vi.mock("maplibre-gl", () => {
  class FakeMap {
    dragPan = { enable: () => {}, disable: () => {} }
    on() {
      return this
    }
    off() {
      return this
    }
    addControl() {
      return this
    }
    setStyle() {
      return this
    }
    resize() {
      return this
    }
    remove() {}
    fitBounds() {
      return this
    }
    flyTo() {
      return this
    }
    getZoom() {
      return 0
    }
    unproject() {
      return { lng: 0, lat: 0 }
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
  // The map feature registers its bundled worker at module scope, so the
  // stand-in needs the hook even when no Map is ever constructed.
  return { Map: FakeMap, setWorkerUrl: () => {} }
})

vi.mock("@deck.gl/mapbox", () => {
  class FakeMapboxOverlay {
    setProps() {}
    onAdd() {
      return document.createElement("div")
    }
    onRemove() {}
  }
  return { MapboxOverlay: FakeMapboxOverlay }
})

// Silences jsdom's "Not implemented" log on canvas getContext. The null
// context means real echarts cannot draw under jsdom and throws on dispose,
// so echarts is faked below; remove one stub and revisit the other.
HTMLCanvasElement.prototype.getContext = (() =>
  null) as typeof HTMLCanvasElement.prototype.getContext

// Charts load echarts lazily, so a page test that ends before or after the
// import resolves would otherwise race a real chart against cleanup. A
// file-level `vi.mock("echarts")` overrides this fake; `vi.unmock("echarts")`
// brings back the real library.
vi.mock("echarts", () => ({
  init: (dom: HTMLElement) => ({
    setOption() {},
    resize() {},
    dispose() {},
    on() {},
    off() {},
    dispatchAction() {},
    getDom: () => dom,
  }),
}))

// Toasts are recorded, not rendered; assert on them with `toasts()` from the harness.
vi.mock("sonner", async () => {
  const { recordToast } = await import("./toast-spy")
  const toast = Object.assign(() => undefined, {
    success: (message: unknown, options?: ToastOptions) => recordToast("success", message, options),
    error: (message: unknown, options?: ToastOptions) => recordToast("error", message, options),
    warning: (message: unknown, options?: ToastOptions) => recordToast("warning", message, options),
    info: (message: unknown, options?: ToastOptions) => recordToast("info", message, options),
  })
  return { toast, Toaster: () => null }
})

// The api client builds same-origin relative URLs, which the browser resolves and
// Node's Request refuses. Resolve them here so tests exercise the real client.
const NodeRequest = globalThis.Request
globalThis.Request = class extends NodeRequest {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(
      typeof input === "string" && input.startsWith("/") ? new URL(input, location.origin) : input,
      init,
    )
  }
} as typeof Request

afterEach(() => {
  cleanup()
  resetToasts()
  localStorage.clear()
  vi.useRealTimers()
})
