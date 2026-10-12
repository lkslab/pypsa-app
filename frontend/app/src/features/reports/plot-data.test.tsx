/**
 * `PlotDataProvider` + `usePlotRender` in isolation, without a Tiptap editor
 * around them. `PlotNodeView.test.tsx` covers the same batching behaviour
 * wired through real plot nodes, this file pins the batching/chunking/resolve
 * rules against a bare probe component instead.
 */
import { useEffect, useState } from "react"
import { render, waitFor } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import type { PlotRender } from "@/lib/api/client"
import { stubFetch, testQueryClient, type FetchStub, type RecordedRequest } from "@/test/query-harness"
import { PlotDataProvider } from "./plot-data"
import { usePlotRender, type PlotRenderState, type PlotSpecInput } from "./plot-render"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function renderResponse(kind: string, network: string): PlotRender {
  return {
    kind,
    network,
    chart: "bar",
    params: {},
    option: { series: [{ type: "bar", name: kind, data: [1, 2, 3] }] },
    frame: { columns: ["a"], rows: [[1]] },
    frame_defaults: { title: `${kind} title`, subtitle: null, unit: "MW" },
  }
}

/** Routes `/plots/batch` by echoing back one `ok` result per spec key, keyed
 * off the spec's own `kind`/`network` so a test can tell which network's
 * request landed where. */
function routeBatchByKind() {
  http.route(
    "/api/v1/plots/batch",
    (request: RecordedRequest) => {
      const body = request.body as { specs: { key: string; kind: string; network: string }[] }
      const results: Record<string, { ok: PlotRender }> = {}
      for (const spec of body.specs) {
        results[spec.key] = { ok: renderResponse(spec.kind, spec.network) }
      }
      return { results }
    },
    200,
  )
}

function Probe({ spec, onState }: { spec: PlotSpecInput; onState: (s: PlotRenderState) => void }) {
  const state = usePlotRender(spec)
  useEffect(() => {
    onState(state)
  })
  return null
}

function setup(children: React.ReactNode) {
  const qc = testQueryClient()
  render(
    <QueryClientProvider client={qc}>
      <PlotDataProvider>{children}</PlotDataProvider>
    </QueryClientProvider>,
  )
}

describe("PlotDataProvider / usePlotRender", () => {
  it("collects specs mounted in the same tick into one batch request", async () => {
    routeBatchByKind()
    const states: Record<string, PlotRenderState> = {}

    setup(
      <>
        <Probe spec={{ kind: "capacity", projectId: "p1", network: "11111111-1111-1111-1111-111111111111", params: {} }} onState={(s) => (states.a = s)} />
        <Probe spec={{ kind: "energy", projectId: "p1", network: "22222222-2222-2222-2222-222222222222", params: {} }} onState={(s) => (states.b = s)} />
      </>,
    )

    await waitFor(() => expect(states.a?.status).toBe("ok"))
    await waitFor(() => expect(states.b?.status).toBe("ok"))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(1)
    expect((batchRequests[0].body as { specs: unknown[] }).specs).toHaveLength(2)
    expect(states.a?.data?.kind).toBe("capacity")
    expect(states.b?.data?.kind).toBe("energy")
  })

  it("splits 31 specs mounted together into two batch calls", async () => {
    routeBatchByKind()
    const states: PlotRenderState[] = Array.from({ length: 31 }, () => ({ status: "loading" }) as PlotRenderState)

    setup(
      <>
        {Array.from({ length: 31 }, (_, i) => (
          <Probe
            key={i}
            spec={{
              kind: "capacity",
              projectId: "p1",
              network: `33333333-3333-3333-3333-${String(i).padStart(12, "0")}`,
              params: {},
            }}
            onState={(s) => (states[i] = s)}
          />
        ))}
      </>,
    )

    await waitFor(() => expect(states.every((s) => s.status === "ok")).toBe(true))

    const batchRequests = http.requests.filter((r) => r.path === "/api/v1/plots/batch")
    expect(batchRequests).toHaveLength(2)
    const sizes = batchRequests
      .map((r) => (r.body as { specs: unknown[] }).specs.length)
      .sort((a, b) => b - a)
    expect(sizes).toEqual([30, 1])
  })

  it("resolves a spec changed after the first render through renderPlot, not the batch", async () => {
    routeBatchByKind()
    http.route("/api/v1/plots/render", (request: RecordedRequest) => {
      const body = request.body as { kind: string; network: string }
      return renderResponse(body.kind, body.network)
    })
    let state: PlotRenderState = { status: "loading" }
    const setSpecRef: { current: (spec: PlotSpecInput) => void } = { current: () => {} }

    function Host() {
      const [spec, setter] = useState<PlotSpecInput>({ kind: "capacity", projectId: "p1", network: "11111111-1111-1111-1111-111111111111", params: {} })
      useEffect(() => {
        setSpecRef.current = setter
      }, [setter])
      const result = usePlotRender(spec)
      useEffect(() => {
        state = result
      })
      return null
    }

    setup(<Host />)
    await waitFor(() => expect(state.status).toBe("ok"))
    expect(http.requests.filter((r) => r.path === "/api/v1/plots/batch")).toHaveLength(1)
    expect(http.requests.filter((r) => r.path === "/api/v1/plots/render")).toHaveLength(0)

    setSpecRef.current({ kind: "energy", projectId: "p1", network: "22222222-2222-2222-2222-222222222222", params: {} })

    await waitFor(() => expect(state.data?.kind).toBe("energy"))
    // The change went through the single-spec route, not a second batch call.
    expect(http.requests.filter((r) => r.path === "/api/v1/plots/batch")).toHaveLength(1)
    expect(http.requests.filter((r) => r.path === "/api/v1/plots/render")).toHaveLength(1)
  })

  it("surfaces a batch item's error", async () => {
    http.route("/api/v1/plots/batch", { results: { "0": { error: { status: 422, detail: "bad params" } } } })
    let state: PlotRenderState = { status: "loading" }

    setup(<Probe spec={{ kind: "capacity", projectId: "p1", network: "11111111-1111-1111-1111-111111111111", params: {} }} onState={(s) => (state = s)} />)

    await waitFor(() => expect(state.status).toBe("error"))
    expect(state.error).toBe("bad params")
  })
})
