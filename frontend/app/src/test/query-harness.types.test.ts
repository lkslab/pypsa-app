/**
 * Compile-time contract of the schema-typed `route`. vitest does not typecheck,
 * so the `@ts-expect-error` lines are enforced by `tsc -b` (part of the checked
 * build); the runtime test at the bottom keeps vitest from rejecting the file
 * and pins the stub's fallthrough behaviour.
 */
import { expect, it } from "vitest"
import { stubFetch, type FetchStub, type RouteBody } from "./query-harness"

const networkDetail = {
  path: "results/networks/base.record",
  state: "ready",
  name: "base",
  origin: "workflow",
  effective_role: "editor",
} satisfies RouteBody<"/api/v1/projects/p1/networks/detail">

// Never called: these lines exist for tsc alone.
export function routeTypeContract(stub: FetchStub): void {
  // A complete schema-shaped body at a parameterised path compiles.
  stub.route("/api/v1/projects/p1/networks/detail", networkDetail)

  // The same body without its required `effective_role` field is rejected.
  // Written as a `satisfies` check (like `networkDetail` above) so the error
  // anchors on the literal in every tsc version, not on a line that moves
  // between them.
  const _missingRole = {
    path: "results/networks/base.record",
    state: "ready",
    name: "base",
    origin: "workflow",
    // @ts-expect-error missing required `effective_role`
  } satisfies RouteBody<"/api/v1/projects/p1/networks/detail">
  void _missingRole

  // @ts-expect-error a path matching no schema key rejects any body
  stub.route("/api/v1/does-not-exist", { anything: true })

  // The concrete listing path matches only the listing template (a `networks/detail`
  // key needs another segment): the listing shape compiles, the detail shape does not.
  stub.route("/api/v1/projects/p1/networks", { data: [] })
  // @ts-expect-error the detail shape at the listing path
  stub.route("/api/v1/projects/p1/networks", networkDetail)

  // An explicit status opts out of the check, for error bodies and the like.
  stub.route("/api/v1/projects/p1/networks/detail", { detail: "not found" }, 404)

  // A function body opts out too, for per-request branching.
  stub.route("/api/v1/projects/p1/files", (request) => ({ echoed: request.url }))
}

it("serves a routed body and falls through to {} for unrouted paths", async () => {
  const http = stubFetch()
  http.route("/api/v1/projects/p1/networks", { data: [] })

  const routed = await fetch("http://localhost/api/v1/projects/p1/networks")
  expect(await routed.json()).toEqual({ data: [] })

  const unrouted = await fetch("http://localhost/api/v1/unrouted")
  expect(await unrouted.json()).toEqual({})

  // A project's network listing is read everywhere, so it defaults to an empty one.
  const listing = await fetch("http://localhost/api/v1/projects/p7/networks")
  expect(await listing.json()).toEqual({ data: [] })
})
