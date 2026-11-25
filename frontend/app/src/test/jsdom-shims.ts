/**
 * Shims for DOM APIs the mounted app shell touches that jsdom lacks. Import
 * for side effects from any suite that renders the route table.
 */
import { vi } from "vitest"

// The Execution tab opens an EventSource, which jsdom does not implement.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

// The list pages scroll inside a Base UI scroll area, which asks its viewport
// for running animations on a timer that outlives the test. jsdom has no Web
// Animations, and the throw would surface as an unhandled error.
Element.prototype.getAnimations ??= () => []
