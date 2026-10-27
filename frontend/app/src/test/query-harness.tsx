/**
 * Minimal rig for exercising the hooks in lib/api/queries/: a QueryClient with
 * retries off, and a fetch stub that records what was asked for. Tests assert on
 * the request that went out and on the cache keys that were invalidated, which
 * is where the interesting behaviour of that module lives.
 */
import type { ReactNode } from "react"
import { MemoryRouter } from "react-router"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { vi } from "vitest"
import type {
  MapFramesResponse,
  MapGeoResponse,
  MapMetricsResponse,
  MapSourcesResponse,
  SourceValuesResponse,
} from "@/lib/api/client"
import type { components, paths } from "@/lib/api/schema"

type SchemaKey = keyof paths & string

/** "/api/v1/projects/{project_id}/networks/map" → `/api/v1/projects/${string}/networks/map` */
type PatternOf<K extends string> = K extends `${infer Head}{${string}}${infer Tail}`
  ? `${Head}${string}${PatternOf<Tail>}`
  : K

/**
 * The schema key(s) a concrete path resolves to. A key that is itself the path
 * wins outright; otherwise every template-matching key contributes, so a path
 * matching two templates gets the union of both bodies.
 */
type MatchKey<S extends string> = S extends SchemaKey
  ? S
  : { [K in SchemaKey]: S extends PatternOf<K> ? K : never }[SchemaKey]

type JsonBody<R> = R extends { content: { "application/json": infer B } } ? B : never

type SuccessBody<Op> = Op extends { responses: infer R }
  ? { [C in Extract<keyof R, 200 | 201 | 202 | 204>]: JsonBody<R[C]> }[Extract<
      keyof R,
      200 | 201 | 202 | 204
    >]
  : never

/** GET 200 body of a key; for a key with no GET, the other methods' 2xx bodies. */
type BodyOfKey<K extends SchemaKey> = [SuccessBody<paths[K]["get"]>] extends [never]
  ? SuccessBody<paths[K]["put"] | paths[K]["post"] | paths[K]["delete"] | paths[K]["patch"]>
  : SuccessBody<paths[K]["get"]>

/** `S` when it resolves to at least one schema key, `never` otherwise. */
export type ApiPath<S extends string> = [MatchKey<S>] extends [never] ? never : S

/** The schema-permitted response body for a concrete path, `never` for a typo. */
export type RouteBody<S extends string> = MatchKey<S> extends infer K
  ? K extends SchemaKey
    ? BodyOfKey<K>
    : never
  : never

/**
 * A map response with nothing to draw, for tests that mount a network tab
 * without exercising the map lens itself, the default view, so most of them
 * do. Route it at `/api/v1/projects/{id}/networks/map` to keep MapView's mount from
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
    geometry: [],
  },
}

/**
 * A map metrics response with nothing to draw, the unsolved-network shape:
 * has_results false, results-only arrays null. Route it at
 * `/api/v1/projects/{id}/networks/map/metrics` alongside EMPTY_MAP_GEO.
 */
export const EMPTY_MAP_METRICS: MapMetricsResponse = {
  carrier: null,
  has_results: false,
  transmission_carriers: [],
  units: {
    installed_capacity: "MW",
    optimal_capacity: "MW",
    expanded_capacity: "MW",
    capex: "currency",
    nominal_capacity: "MW",
  },
  buses: {
    bus: [],
    carrier: [],
    installed_capacity: [],
    optimal_capacity: null,
    expanded_capacity: null,
    capex: null,
  },
  branches: {
    component: [],
    name: [],
    carrier: [],
    nominal_capacity: [],
    optimal_capacity: null,
    expanded_capacity: null,
  },
}

/**
 * A map frames response with nothing to draw, the unsolved-network shape:
 * has_results false, steps/buses/branches empty. Route it at
 * `/api/v1/projects/{id}/networks/map/frames` alongside EMPTY_MAP_GEO and EMPTY_MAP_METRICS.
 */
export const EMPTY_MAP_FRAMES: MapFramesResponse = {
  carrier: null,
  has_results: false,
  datetime: true,
  step: "W",
  horizon: null,
  units: { energy_balance: "MWh", flow: "MW" },
  transmission_carriers: [],
  steps: { start: [], weight: [] },
  buses: { bus: [], carrier: [], energy: [] },
  branches: { name: [], component: [], carrier: [], flow: [] },
}

/**
 * A map source catalog with nothing to bind to, for tests that mount the
 * encoding editor without exercising its source pickers. Route it at
 * `/api/v1/projects/{id}/networks/map/sources` alongside the other EMPTY_MAP_* bodies.
 */
export const EMPTY_MAP_SOURCES: MapSourcesResponse = {
  statistics: {},
  attributes: {},
}

/**
 * A single-row source values response, the static (non-time-varying) shape:
 * one member, no time axis. Route it at `/api/v1/projects/{id}/networks/map/values`
 * alongside EMPTY_MAP_SOURCES.
 */
export const EMPTY_SOURCE_VALUES: SourceValuesResponse = {
  aggregation: null,
  component: "Generator",
  datetime: false,
  dtype: "numeric",
  horizon: null,
  name: [],
  source: "",
  step: "snapshot",
  steps: null,
  time_varying: false,
  unit: null,
  values: [[]],
}

/**
 * Complete bodies for the requests almost every mounted page makes, so tests
 * can route them schema-complete and override only the fields they exercise:
 * `http.route("/api/v1/version/", { ...VERSION, mode: "local" })`.
 */
export const VERSION: components["schemas"]["VersionResponse"] = {
  version: "1.0.0",
  pypsa_version: "1.0.0",
  mode: "server",
  auth_enabled: true,
  runs_enabled: false,
  agent: "ready" as const,
  agent_models: [],
  exec_enabled: true,
  auth: {
    enabled: true,
    registration_enabled: false,
    registration_approval: false,
    setup_required: false,
    password_login_enabled: true,
    oidc_enabled: false,
    oidc_provider_name: null,
  },
  sharing: {
    instance_visible: true,
    member_lookup: true,
  },
  map_style_url: "",
  map_style_url_dark: "",
}

export const ME: components["schemas"]["UserResponse"] = {
  id: "u1",
  username: "alice",
  role: "member",
  status: "active",
  created_at: "2026-01-01T00:00:00Z",
  permissions: [],
}

/** Pagination meta for an empty first page; spread and override `total`/`count`. */
export const LIST_META = { count: 0, limit: 50, offset: 0, total: 0 }

export const RUN: components["schemas"]["RunResponse"] = {
  id: "j1",
  status: "QUEUED",
  kind: "study",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  backend: { id: "b1", is_active: true, name: "local" },
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  keep: [],
}

/** A ready, workflow-produced network listing entry. Spread over it for a variant. */
export const NETWORK_ENTRY: components["schemas"]["NetworkEntry"] = {
  path: "results/networks/base.record",
  state: "ready",
  name: "base",
  origin: "workflow",
  version: "v1",
}

export const RUN_JOBS: components["schemas"]["RunJobsResponse"] = {
  jobs: [
    {
      snakemake_job_id: 1,
      rule: "per_sample",
      status: "COMPLETED",
      wildcards: { sample: "a" },
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:01Z",
      wall_seconds: 1,
      max_rss_mb: 42,
      cpu_seconds: 0.5,
      resources: { mem_mb: 1000 },
      cache: "HIT",
      reason: "output file output/a.txt is a cache hit",
      upstream: [],
    },
    {
      snakemake_job_id: 2,
      rule: "per_sample",
      status: "COMPLETED",
      wildcards: { sample: "b" },
      started_at: "2026-01-01T00:00:01Z",
      finished_at: "2026-01-01T00:00:02Z",
      wall_seconds: 1,
      max_rss_mb: 42,
      cpu_seconds: 0.5,
      resources: { mem_mb: 1000 },
      cache: "STORED",
      reason: "output file output/b.txt was cached",
      upstream: [],
    },
    {
      snakemake_job_id: 3,
      rule: "write_output",
      status: "FAILED",
      upstream: [1, 2],
      error_message: "fixture workflow: failing on purpose",
      traceback: "Traceback (most recent call last):\n  ...\nRuntimeError: failing on purpose",
      log_path: "logs/write_output.log",
      finished_at: "2026-01-01T00:00:03Z",
      cache: null,
      reason: null,
    },
  ],
  rules: [
    {
      rule: "per_sample",
      jobs: 2,
      completed: 2,
      failed: 0,
      cached: 1,
      wall_total_seconds: 2,
      wall_max_seconds: 1,
      cpu_seconds: 1,
      mem_mb_requested_max: 1000,
      peak_rss_mb: 42,
    },
    {
      rule: "write_output",
      jobs: 1,
      completed: 0,
      failed: 1,
      cached: 0,
      wall_total_seconds: null,
      wall_max_seconds: null,
      cpu_seconds: null,
      mem_mb_requested_max: null,
      peak_rss_mb: null,
    },
  ],
  rulegraph: null,
}

export const EMPTY_CONTENTS: components["schemas"]["ProjectContentsResponse"] = {
  reports: [],
  runs: [],
  sessions: [],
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
   * Bodies are checked against the OpenAPI schema of the matched path; an
   * explicit status (error bodies) or a function body (endpoints that answer
   * differently per query param, e.g. the filesystem browser) opts out.
   */
  route: {
    <S extends string>(path: S & ApiPath<S>, body: RouteBody<S>): void
    (path: string, body: unknown, status: number): void
    (path: string, body: (request: RecordedRequest) => unknown, status?: number): void
  }
  last: () => RecordedRequest | undefined
}

/**
 * What an unrouted path answers. A project's network listing is read by the tab
 * strip, the title and the explorer alike, so a bare `{}` would crash every test
 * that mounts one without caring about networks; an empty listing is the neutral reply.
 */
const unroutedBody = (path: string): unknown =>
  /^\/api\/v1\/projects\/[^/]+\/networks$/.test(path) ? { data: [] } : {}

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

      const next = queued.shift() ?? routes.get(path) ?? { body: unroutedBody(path), status: 200 }
      const resolved =
        typeof next.body === "function"
          ? await (next.body as (request: RecordedRequest) => unknown)(recorded)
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
    route: (path: string, body: unknown, status = 200) => {
      routes.set(path, { body, status })
    },
    last: () => requests.at(-1),
  }
}

/**
 * Swaps in a recording clipboard and returns the write spy plus a restore
 * function. Call `restore` in `afterEach`, since `vi.unstubAllGlobals()`
 * doesn't undo an `Object.defineProperty` override. `userEvent.setup()`
 * installs its own clipboard stub on first use, which would otherwise
 * clobber this one, so call `stubClipboard` after setup/render, right
 * before the click that exercises it.
 */
export function stubClipboard(): { writeText: ReturnType<typeof vi.fn>; restore: () => void } {
  const writeText = vi.fn(() => Promise.resolve())
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard")
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true })
  const restore = () => {
    if (original) Object.defineProperty(navigator, "clipboard", original)
    else Reflect.deleteProperty(navigator, "clipboard")
  }
  return { writeText, restore }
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

/**
 * The editor's own open-tabs strip, scoped by its `data-tabstrip` marker. A
 * network tab's SectionBar (its Map/Tables switch) is a second "tab"-rooted
 * widget once it mounts, so a bare `findByRole("tab")` turns ambiguous.
 */
export function editorTabStrip(): HTMLElement {
  const el = document.querySelector<HTMLElement>("[data-tabstrip]")
  if (!el) throw new Error("editorTabStrip: no [data-tabstrip] element is rendered")
  return el
}
