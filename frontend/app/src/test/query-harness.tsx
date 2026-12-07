/**
 * Minimal rig for exercising the hooks in lib/api/queries/: a QueryClient with
 * retries off, and a fetch stub that records what was asked for. Tests assert on
 * the request that went out and on the cache keys that were invalidated, which
 * is where the interesting behaviour of that module lives.
 */
import type { ReactElement, ReactNode } from "react"
import { MemoryRouter } from "react-router"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import {
  render,
  renderHook,
  type RenderHookOptions,
  type RenderHookResult,
  type RenderResult,
} from "@testing-library/react"
import { afterEach, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import { TooltipProvider } from "@/components/ui/tooltip"
import { queryClientOptions } from "@/lib/api/query-client"
import { AuthProvider } from "@/stores/auth-provider"
import type {
  MapGeoResponse,
  MapSourcesResponse,
  NetworkEntry,
  ProjectContentsResponse,
  ProjectResponse,
  SourceValuesResponse,
  UserResponse,
  VersionResponse,
} from "@/lib/api/types"
export { clickToastAction, toasts } from "./toast-spy"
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
export type RouteBody<S extends string> =
  MatchKey<S> extends infer K ? (K extends SchemaKey ? BodyOfKey<K> : never) : never

/**
 * A map response with nothing to draw, for tests that mount a network tab
 * without exercising the map section itself, the default view, so most of them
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
    length: [],
    geometry: [],
  },
}

/** A map source catalog with nothing to bind to, routed at `/api/v1/projects/{id}/networks/map/sources`. */
export const EMPTY_MAP_SOURCES: MapSourcesResponse = {
  statistics: {},
  attributes: {},
}

/** A static source values response, one member and no time axis, routed at `/api/v1/projects/{id}/networks/map/values`. */
export const EMPTY_SOURCE_VALUES: SourceValuesResponse = {
  unit: null,
  signed: false,
  time_varying: false,
  members: [],
  component: null,
  carrier: null,
  steps: null,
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
  currency: "EUR",
  auth_enabled: true,
  runs_enabled: false,
  agent: "ready" as const,
  agent_models: [],
  local_files: false,
  feedback_inbox: true,
  billing: false,
  model_management: null,
  instance_settings: null,
  pixi_available: true,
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
}

export const PROJECT: ProjectResponse = {
  id: "p1",
  name: "Project",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  effective_role: "editor",
  instance_visible: false,
  name_is_default: false,
  path_missing: false,
  via_admin: false,
}

/** Pagination meta for an empty first page; spread and override `total`/`count`. */
export const LIST_META = { count: 0, limit: 50, offset: 0, total: 0 }

export const RUN: components["schemas"]["RunResponse"] = {
  id: "j1",
  status: "QUEUED",
  study_id: null,
  workflow: "https://github.com/PyPSA/pypsa-eur",
  backend: { id: "b1", is_active: true, name: "local" },
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  keep: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  cancelled_for_budget: false,
  core_seconds: null,
  work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
}

/** A ready, workflow-produced network listing entry. Spread over it for a variant. */
export const NETWORK_ENTRY: components["schemas"]["NetworkEntry"] = {
  path: "results/networks/base.record",
  state: "ready",
  name: "base",
  origin: "workflow",
  version: "v1",
}

/** A tagged console as the server serves it: numbered from 1, `[text, job]` for a tagged line. */
export function consoleJson(
  lines: (string | [text: string, job: number | null, error?: boolean])[],
): { n: number; text: string; job: number | null; error: boolean }[] {
  return lines.map((line, i) => {
    const [text, job = null, error = false] = typeof line === "string" ? [line] : line
    return { n: i + 1, text, job, error }
  })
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
    },
    {
      snakemake_job_id: 3,
      rule: "write_output",
      status: "FAILED",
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
  other_session_count: 0,
}

/** A project's map board with no layers, the read behind the explorer's Map row. */
export const emptyMapBoard = (projectId: string): components["schemas"]["Board"] => ({
  scope_kind: "map",
  scope_id: projectId,
  name: "Map",
  version: "v1",
  figures: [],
  hidden: [],
  skipped: [],
})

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
   * differently per query param, e.g. the filesystem browser) opts out. A string
   * body is served as `text/plain` (pass a status, the schema check is JSON-only).
   */
  route: {
    <S extends string>(path: S & ApiPath<S>, body: RouteBody<S>): void
    (path: string, body: unknown, status: number): void
    (path: string, body: (request: RecordedRequest) => unknown, status?: number): void
  }
  last: () => RecordedRequest | undefined
  /** Requests no route or queued reply answered; the test fails when non-empty. */
  unrouted: RecordedRequest[]
  hasRoute: (path: string) => boolean
}

/** Stubs of the running test, checked by the `afterEach` below. */
const stubs: FetchStub[] = []

/** Throws when a stub of the running test answered a request no route covered. */
export function assertNoUnroutedRequests(): void {
  const leaked = stubs.splice(0).flatMap((stub) => stub.unrouted)
  if (leaked.length > 0) {
    throw new Error(
      `unrouted requests on the fetch stub:\n${leaked.map((r) => `  ${r.method} ${r.path}`).join("\n")}`,
    )
  }
}

afterEach(assertNoUnroutedRequests)

export function stubFetch(): FetchStub {
  const unrouted: RecordedRequest[] = []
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

      let next = queued.shift() ?? routes.get(path)
      if (!next) {
        unrouted.push(recorded)
        next = {
          body: { detail: `unrouted in test: ${request.method} ${path}` },
          status: 404,
        }
      }
      const resolved =
        typeof next.body === "function"
          ? await (next.body as (request: RecordedRequest) => unknown)(recorded)
          : next.body
      // A string body is a text endpoint's payload (a config snapshot); everything else is JSON.
      const isText = typeof resolved === "string"
      return new Response(
        next.status === 204 ? null : isText ? resolved : JSON.stringify(resolved),
        {
          status: next.status,
          headers: {
            "content-type": isText ? "text/plain" : "application/json",
          },
        },
      )
    }),
  )

  const stub: FetchStub = {
    requests,
    unrouted,
    reply: (body, status = 200) => queued.push({ body, status }),
    route: (path: string, body: unknown, status = 200) => {
      routes.set(path, { body, status })
    },
    last: () => requests.at(-1),
    hasRoute: (path) => routes.has(path),
  }
  stubs.push(stub)
  return stub
}

/** The requests a test made itself: everything but the `AuthProvider`'s `/version/` and `/auth/me` reads. */
export function apiRequests(stub: FetchStub): RecordedRequest[] {
  return stub.requests.filter((r) => r.path !== "/api/v1/version/" && r.path !== "/api/v1/auth/me")
}

/** Routes `/version/` and `/auth/me` so the real `AuthProvider` resolves; `me: null` answers 401. */
export function routeAuth(
  stub: FetchStub,
  opts: { version?: Partial<VersionResponse>; me?: UserResponse | null } = {},
): void {
  stub.route("/api/v1/version/", { ...VERSION, ...opts.version })
  const me = opts.me === undefined ? ME : opts.me
  if (me === null) stub.route("/api/v1/auth/me", { detail: "Not authenticated" }, 401)
  else stub.route("/api/v1/auth/me", me)
}

/** Routes a project's detail, network listing, contents and map board. */
export function routeProject(
  stub: FetchStub,
  project: ProjectResponse,
  opts: { networks?: NetworkEntry[]; contents?: ProjectContentsResponse } = {},
): void {
  const base = `/api/v1/projects/${project.id}`
  stub.route(base, project, 200)
  stub.route(`${base}/networks`, { data: opts.networks ?? [] }, 200)
  stub.route(`${base}/contents`, opts.contents ?? EMPTY_CONTENTS, 200)
  stub.route(`${base}/boards/map`, emptyMapBoard(project.id), 200)
}

/**
 * Swaps in a recording clipboard and returns the write spy plus a restore
 * function. Call `restore` in `afterEach`, since `vi.unstubAllGlobals()`
 * doesn't undo an `Object.defineProperty` override. `userEvent.setup()`
 * installs its own clipboard stub on first use, which would otherwise
 * clobber this one, so call `stubClipboard` after setup/render, right
 * before the click that exercises it.
 */
export function stubClipboard(): {
  writeText: ReturnType<typeof vi.fn>
  restore: () => void
} {
  const writeText = vi.fn(() => Promise.resolve())
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard")
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  })
  const restore = () => {
    if (original) Object.defineProperty(navigator, "clipboard", original)
    else Reflect.deleteProperty(navigator, "clipboard")
  }
  return { writeText, restore }
}

/** The app's query client options without retries or caching, so tests see each failure once. */
export function testQueryClient(): QueryClient {
  return new QueryClient({
    ...queryClientOptions,
    defaultOptions: {
      ...queryClientOptions.defaultOptions,
      queries: {
        ...queryClientOptions.defaultOptions?.queries,
        retry: false,
        gcTime: 0,
      },
      mutations: { retry: false },
    },
  })
}

export interface RenderAppOptions {
  /** The initial location, or a history whose last entry is current. */
  route?: string | string[]
  stub?: FetchStub
  client?: QueryClient
  auth?: Parameters<typeof routeAuth>[1]
}

interface AppRig {
  client: QueryClient
  stub: FetchStub
  tree: (children: ReactNode) => ReactElement
}

function appRig({ route = "/", stub, client, auth }: RenderAppOptions): AppRig {
  const entries = typeof route === "string" ? [route] : route
  const current = entries.at(-1) ?? "/"
  const rigClient = client ?? testQueryClient()
  const rigStub = stub ?? stubFetch()
  // A test that routed both paths itself keeps its own bodies.
  if (auth || !(rigStub.hasRoute("/api/v1/version/") && rigStub.hasRoute("/api/v1/auth/me"))) {
    routeAuth(rigStub, auth)
  }
  return {
    client: rigClient,
    stub: rigStub,
    tree: (children) => (
      <QueryClientProvider client={rigClient}>
        <AuthProvider>
          <TooltipProvider>
            <MemoryRouter initialEntries={entries}>
              <QueryBoundary resetKey={current}>{children}</QueryBoundary>
            </MemoryRouter>
          </TooltipProvider>
        </AuthProvider>
      </QueryClientProvider>
    ),
  }
}

/** Renders `ui` under the app's providers over a fetch stub with auth routed. */
export function renderApp(
  ui: ReactElement,
  opts: RenderAppOptions = {},
): RenderResult & { client: QueryClient; stub: FetchStub } {
  const { client, stub, tree } = appRig(opts)
  return { ...render(tree(ui)), client, stub }
}

/** `renderApp` for a hook. */
export function renderAppHook<Result, Props>(
  hook: (props: Props) => Result,
  opts: RenderAppOptions & { initialProps?: Props } = {},
): RenderHookResult<Result, Props> & { client: QueryClient; stub: FetchStub } {
  const { client, stub, tree } = appRig(opts)
  const options: RenderHookOptions<Props> = {
    wrapper: ({ children }) => tree(children),
    initialProps: opts.initialProps,
  }
  return { ...renderHook(hook, options), client, stub }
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
