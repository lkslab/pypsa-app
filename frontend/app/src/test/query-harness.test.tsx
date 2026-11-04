import { describe, expect, it, vi } from "vitest"
import { screen, waitFor } from "@testing-library/react"
import { toast } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import {
  VERSION,
  assertNoUnroutedRequests,
  clickToastAction,
  renderApp,
  routeAuth,
  stubFetch,
  toasts,
} from "./query-harness"

function Mode() {
  return <p>mode:{useAuth().mode}</p>
}

describe("unrouted requests", () => {
  it("answers with 404 and records the request", async () => {
    const stub = stubFetch()
    const response = await fetch("http://localhost/api/v1/nowhere")
    expect(response.status).toBe(404)
    expect(await response.json()).toEqual({ detail: "unrouted in test: GET /api/v1/nowhere" })
    expect(stub.unrouted.map((r) => `${r.method} ${r.path}`)).toEqual(["GET /api/v1/nowhere"])
    // The check drains what it inspects, so the module's afterEach finds a clean slate.
    expect(() => assertNoUnroutedRequests()).toThrow(/GET \/api\/v1\/nowhere/)
  })

  it("passes when every request was routed", async () => {
    const stub = stubFetch()
    stub.route("/api/v1/version/", VERSION)
    await fetch("http://localhost/api/v1/version/")
    expect(() => assertNoUnroutedRequests()).not.toThrow()
  })
})

describe("routeAuth", () => {
  it("answers /auth/me with 401 for a null user", async () => {
    const stub = stubFetch()
    routeAuth(stub, { me: null })
    expect((await fetch("http://localhost/api/v1/auth/me")).status).toBe(401)
  })
})

describe("text routes", () => {
  it("serves a string body as text/plain", async () => {
    const stub = stubFetch()
    stub.route("/api/v1/runs/r1/config", "run:\n  a: 1", 200)
    const response = await fetch("http://localhost/api/v1/runs/r1/config")
    expect(response.headers.get("content-type")).toBe("text/plain")
    expect(await response.text()).toBe("run:\n  a: 1")
  })
})

describe("renderApp", () => {
  it("resolves the real AuthProvider to authenticated", async () => {
    renderApp(<Mode />)
    await waitFor(() => expect(screen.getByText("mode:authenticated")).toBeInTheDocument())
  })

  it("resolves to anonymous when me is null", async () => {
    renderApp(<Mode />, { auth: { me: null } })
    await waitFor(() => expect(screen.getByText("mode:anonymous")).toBeInTheDocument())
  })
})

describe("toasts", () => {
  it("records a toast.success", () => {
    toast.success("saved")
    expect(toasts()).toEqual([{ kind: "success", message: "saved" }])
  })

  it("clicks a toast's action by index", () => {
    const onClick = vi.fn()
    toast.success("saved", { action: { label: "Open", onClick } })
    expect(toasts()).toEqual([{ kind: "success", message: "saved", action: "Open" }])
    clickToastAction(0)
    expect(onClick).toHaveBeenCalledTimes(1)
  })
})
