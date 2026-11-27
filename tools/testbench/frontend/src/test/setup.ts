import "@testing-library/jest-dom/vitest"
import { cleanup } from "@testing-library/react"
import { afterEach, vi } from "vitest"

// jsdom ships no matchMedia, and the theme toggle asks for it the moment it loads.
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

// Base UI's popups measure and observe their anchors, but jsdom has neither API.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

Element.prototype.scrollIntoView ??= () => {}

// The api client builds same-origin relative URLs, which the browser resolves and
// Node's Request refuses. Resolve them here so tests exercise the real client.
const NodeRequest = globalThis.Request
globalThis.Request = class extends NodeRequest {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(typeof input === "string" && input.startsWith("/") ? new URL(input, location.origin) : input, init)
  }
} as typeof Request

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.useRealTimers()
})
