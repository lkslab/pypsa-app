/**
 * The Figure ranking panel: the chart over the session's figure decisions and
 * the latest decision's candidates against their bars, the wrapped legend
 * that toggles a line, or a note while the ranker has decided nothing yet.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { FigureRankingPanel } from "./FigureRankingPanel"

const setOption = vi.fn()
const init = vi.fn(() => ({
  setOption,
  dispose: vi.fn(),
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getZr: () => ({ on: vi.fn() }),
}))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))
vi.mock("echarts/theme/dark", () => ({}))

type Decision = components["schemas"]["FigureDecisionTrace"]

const PATH = "/api/v1/agent/sessions/s1/figure-decisions"

const DECISION: Decision = {
  id: "d1",
  index: 1,
  created_at: "2026-10-27T10:00:00Z",
  message_id: null,
  mode: "turn",
  provider: "jev",
  stage: "post-oracle",
  skipped: null,
  cost: 0.4,
  terms: { base: 0.35, fatigue: 0.05 },
  fire_bar: 0.53,
  ref_bar: 0.65,
  k: 2,
  model_cost: 0.0012,
  candidates: [
    {
      row_id: "networks/eur.nc#06-cost-treemap",
      alias: "f1",
      slug: "06-cost-treemap",
      label: "System cost (eur)",
      family: "results",
      rank: 1,
      value: 0.72,
      relevance: 0.85,
      p_none: 0.15,
      prior: 0.6,
      novelty: 1,
      stage_fit: 1,
      inputs_open: 0,
      entropy: 0.3,
      bar: 0.56,
      tier: "ref",
      entry_id: "e1",
    },
    {
      row_id: "networks/eur.nc#08-fuel-prices",
      alias: "f2",
      slug: "08-fuel-prices",
      label: "Fuel prices (eur)",
      family: "results",
      rank: 2,
      value: 0.4,
      relevance: 0.5,
      p_none: 0.15,
      prior: 0.45,
      novelty: 1,
      stage_fit: 1,
      inputs_open: 0,
      entropy: 0.6,
      bar: 0.65,
      tier: null,
      entry_id: null,
    },
  ],
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

const setup = (decisions: Decision[]) => {
  http.route(PATH, decisions)
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <FigureRankingPanel sessionId="s1" />
    </Wrapper>,
  )
}

describe("FigureRankingPanel", () => {
  it("lists the latest decision's candidates with their headroom and tier", async () => {
    setup([DECISION])

    expect(await screen.findByRole("cell", { name: "System cost (eur)" })).toBeInTheDocument()
    expect(screen.getByText("+0.16")).toBeInTheDocument()
    expect(screen.getByText("-0.25")).toBeInTheDocument()
    expect(screen.getByText("chat card")).toBeInTheDocument()
    expect(screen.getByText(/T1 · turn · jev · post-oracle/)).toBeInTheDocument()
  })

  it("hides a line from its legend entry", async () => {
    setup([DECISION])

    const entry = await screen.findByRole("button", { name: "System cost (eur)" })
    expect(entry).toHaveAttribute("aria-pressed", "true")
    fireEvent.click(entry)

    expect(entry).toHaveAttribute("aria-pressed", "false")
    const last = setOption.mock.calls.at(-1)![0] as { legend: { selected: Record<string, boolean> } }
    expect(last.legend.selected["System cost (eur)"]).toBe(false)
  })

  it("says why a skipped decision ranked nothing", async () => {
    setup([{ ...DECISION, skipped: "no_provider", candidates: [], cost: null, fire_bar: null, ref_bar: null, terms: {} }])

    expect(await screen.findByText(/Skipped: no decision model/)).toBeInTheDocument()
  })

  it("explains an empty session", async () => {
    setup([])

    expect(await screen.findByText(/No figure decisions yet/)).toBeInTheDocument()
  })
})
