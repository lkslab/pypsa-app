/**
 * Minimal rig for exercising the hooks in lib/api/queries.ts: a QueryClient with
 * retries off, and a fetch stub that records what was asked for. Tests assert on
 * the request that went out and on the cache keys that were invalidated, which
 * is where the interesting behaviour of that module lives.
 */
import type { ReactNode } from "react"
import { MemoryRouter } from "react-router"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { vi } from "vitest"
import type { MapGeoResponse } from "@/lib/api/client"

/**
 * A map response with nothing to draw, for tests that mount a network tab
 * without exercising the map lens itself — the default view, so most of them
 * do. Route it at `/api/v1/networks/{id}/map` to keep MapView's mount from
 * falling through the fetch stub's generic `{}` and crashing on a shape it
 * never expects.
 */
export const EMPTY_MAP_GEO: MapGeoResponse = {
  carrier: null,
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: { name: [], bus: [], x: [], y: [], country: [], v_nom: [] },
  edges: {
    name: [],
    component: [],
    carrier: [],
    loc0: [],
    loc1: [],
    x0: [],
    y0: [],
    x1: [],
    y1: [],
    capacity: [],
    length: [],
  },
}

export interface RecordedRequest {
  method: string
  path: string
  /** Full URL, for the tests that assert on query params. */
  url: string
  body: unknown
}

export interface FetchStub {
  requests: RecordedRequest[]
  /** Queue one response for the next request. Falls back to a route, then `{}` with 200. */
  reply: (body: unknown, status?: number) => void
  /**
   * Standing response for a path, for the queries a component makes on mount.
   * A function body receives the request, for endpoints that answer differently
   * per query param (e.g. the filesystem browser).
   */
  route: {
    (path: string, body: (request: RecordedRequest) => unknown, status?: number): void
    (path: string, body: unknown, status?: number): void
  }
  last: () => RecordedRequest | undefined
}

export function stubFetch(): FetchStub {
  const requests: RecordedRequest[] = []
  const queued: { body: unknown; status: number }[] = []
  const routes = new Map<string, { body: unknown; status: number }>()

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      let body: unknown = null
      try {
        const text = await request.clone().text()
        body = text ? JSON.parse(text) : null
      } catch {
        body = null // FormData and other non-JSON bodies
      }
      const path = new URL(request.url).pathname
      const recorded = { method: request.method, path, url: request.url, body }
      requests.push(recorded)

      const next = queued.shift() ?? routes.get(path) ?? { body: {}, status: 200 }
      const resolved =
        typeof next.body === "function"
          ? (next.body as (request: RecordedRequest) => unknown)(recorded)
          : next.body
      return new Response(next.status === 204 ? null : JSON.stringify(resolved), {
        status: next.status,
        headers: { "content-type": "application/json" },
      })
    }),
  )

  return {
    requests,
    reply: (body, status = 200) => queued.push({ body, status }),
    route: (path, body, status = 200) => routes.set(path, { body, status }),
    last: () => requests.at(-1),
  }
}

export function testQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  })
}

export function wrapper(client: QueryClient, initialEntries: string[] = ["/"]) {
  // The app always runs under a router, and mutation hooks navigate on success.
  return ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </MemoryRouter>
  )
}

/** The query keys that were invalidated, in order, for assertions. */
export function recordInvalidations(client: QueryClient): unknown[][] {
  const seen: unknown[][] = []
  const original = client.invalidateQueries.bind(client)
  vi.spyOn(client, "invalidateQueries").mockImplementation((filters, options) => {
    if (filters?.queryKey) seen.push(filters.queryKey as unknown[])
    return original(filters, options)
  })
  return seen
}
