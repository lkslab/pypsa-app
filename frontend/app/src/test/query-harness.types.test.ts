/**
 * Compile-time contract of the schema-typed `route`. vitest does not typecheck,
 * so the `@ts-expect-error` lines are enforced by `tsc -b` (part of the checked
 * build); the runtime test at the bottom keeps vitest from rejecting the file
 * and pins the stub's fallthrough behaviour.
 */
import { expect, it } from "vitest"
import { stubFetch, type FetchStub, type RouteBody } from "./query-harness"

const networkDetail = {
  id: "n1",
  name: "n1",
  filename: "n1.nc",
  created_at: "2026-01-01T00:00:00Z",
  visibility: "private",
  effective_visibility: "private",
  record_missing: false,
  owner: { id: "u1", username: "alice" },
} satisfies RouteBody<"/api/v1/networks/n1">

// Never called: these lines exist for tsc alone.
export function routeTypeContract(stub: FetchStub): void {
  // A complete schema-shaped body at a parameterised path compiles.
  stub.route("/api/v1/networks/n1", networkDetail)

  // The same body without its required `owner` field is rejected. Written as a
  // `satisfies` check (like `networkDetail` above) so the error anchors on the
  // literal in every tsc version, not on a line that moves between them.
  const _missingOwner = {
    id: "n1",
    name: "n1",
    filename: "n1.nc",
    created_at: "2026-01-01T00:00:00Z",
    visibility: "private",
    effective_visibility: "private",
    record_missing: false,
    // @ts-expect-error missing required `owner`
  } satisfies RouteBody<"/api/v1/networks/n1">
  void _missingOwner

  // @ts-expect-error a path matching no schema key rejects any body
  stub.route("/api/v1/does-not-exist", { anything: true })

  // The exact list key wins over `{network_id}` matching an empty segment:
  // the list shape compiles, the detail shape does not.
  stub.route("/api/v1/networks/", {
    data: [],
    meta: { count: 0, limit: 50, offset: 0, total: 0 },
  })
  // @ts-expect-error the detail shape at the list path
  stub.route("/api/v1/networks/", networkDetail)

  // An explicit status opts out of the check, for error bodies and the like.
  stub.route("/api/v1/networks/n1", { detail: "not found" }, 404)

  // A function body opts out too, for per-request branching.
  stub.route("/api/v1/projects/p1/files", (request) => ({ echoed: request.url }))
}

it("serves a routed body and falls through to {} for unrouted paths", async () => {
  const http = stubFetch()
  http.route("/api/v1/networks/", {
    data: [],
    meta: { count: 0, limit: 50, offset: 0, total: 0 },
  })

  const routed = await fetch("http://localhost/api/v1/networks/")
  expect(await routed.json()).toEqual({
    data: [],
    meta: { count: 0, limit: 50, offset: 0, total: 0 },
  })

  const unrouted = await fetch("http://localhost/api/v1/unrouted")
  expect(await unrouted.json()).toEqual({})
})
