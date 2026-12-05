/** The Usage section: month navigation, balance line, chart, breakdown table and project line. */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MeUsageResponse, MeWalletResponse } from "@/lib/api/types"
import { renderApp, stubFetch, VERSION, type FetchStub } from "@/test/query-harness"
import { currentUtcMonth } from "./month"
import { UsageSection } from "./UsageSection"
import "@/test/jsdom-shims"

vi.mock("@/components/chart", () => ({
  EChart: () => <div data-testid="usage-chart" />,
}))

const month = currentUtcMonth()
const prior = (() => {
  const [y, m] = month.split("-").map(Number)
  const i = y * 12 + (m - 2)
  return `${Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, "0")}`
})()

const USAGE: MeUsageResponse = {
  currency: "EUR",
  month,
  first_month: prior,
  priced: true,
  total: 12_340_000,
  daily: [{ day: `${month}-01`, meter: "llm", amount: 5_000_000, quantity: 1000 }],
  meters: [
    {
      meter: "llm",
      amount: 5_000_000,
      quantity: 1_500_000,
      unit: "token",
      resources: [
        {
          resource: "gpt-5",
          amount: 3_000_000,
          quantity: 900_000,
          unit: "token",
        },
        {
          resource: "mini",
          amount: 2_000_000,
          quantity: 600_000,
          unit: "token",
        },
      ],
    },
    {
      meter: "compute",
      amount: 7_340_000,
      quantity: 7200,
      unit: "core_second",
      resources: [
        {
          resource: "local",
          amount: 7_340_000,
          quantity: 7200,
          unit: "core_second",
        },
      ],
    },
  ],
  projects: [
    {
      project_id: "p1",
      project_name: "Grid",
      amount: 12_340_000,
      runs: 3,
      sessions: 2,
    },
    { project_id: null, project_name: null, amount: 0, runs: 1, sessions: 0 },
  ],
}

const WALLET: MeWalletResponse = {
  currency: "EUR",
  gating: true,
  balance: 12_340_000,
  monthly_credit: 50_000_000,
  next_top_up: "2027-01-01",
  hard_limit: true,
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function setup(wallet: MeWalletResponse, usage: MeUsageResponse = USAGE, version = VERSION) {
  http.route("/api/v1/me/wallet", wallet)
  http.route("/api/v1/me/usage", usage)
  renderApp(<UsageSection />, { stub: http, auth: { version } })
}

describe("UsageSection", () => {
  it("shows balance line, chart and table, expanding Assistant into models", async () => {
    setup(WALLET)
    const line = await screen.findByText(
      (_, el) => el?.tagName === "P" && /^Balance 12\.34 EUR/.test(el.textContent ?? ""),
    )
    expect(line.textContent).toMatch(/Monthly credit 50\.00 EUR/)
    expect(line.textContent).toMatch(/next top-up 1 Jan/)
    expect(line.textContent).toMatch(/hard limit/)
    expect(screen.getByTestId("usage-chart")).toBeInTheDocument()
    expect(screen.getByText("Compute", { selector: "td *, td" })).toBeInTheDocument()
    expect(screen.queryByText("gpt-5")).not.toBeInTheDocument()
    const toggle = screen.getByRole("button", {
      name: /Assistant/,
      expanded: false,
    })
    await userEvent.click(toggle)
    expect(await screen.findByText("gpt-5")).toBeInTheDocument()
    expect(
      screen.getByRole("link", {
        name: /Grid · 12\.34 EUR · 3 runs · 2 sessions/,
      }),
    ).toHaveAttribute("href", "/projects/p1")
    expect(screen.getAllByRole("link")).toHaveLength(1)
  })

  it("keeps the chart and table without a balance line when billing is off", async () => {
    setup({ currency: "EUR", gating: false })
    expect(await screen.findByTestId("usage-chart")).toBeInTheDocument()
    expect(screen.getAllByRole("row").length).toBeGreaterThan(1)
    expect(screen.queryByText(/Balance/)).not.toBeInTheDocument()
  })

  it("shows quantities only when no prices are set", async () => {
    setup(
      { currency: "EUR", gating: false },
      {
        ...USAGE,
        priced: false,
        total: 0,
        daily: [],
        projects: [],
        meters: USAGE.meters.map((m) => ({ ...m, amount: 0 })),
      },
    )
    expect(
      await screen.findByText(
        "No prices are set on this instance, so usage shows raw quantities only.",
      ),
    ).toBeInTheDocument()
    expect(screen.queryByTestId("usage-chart")).not.toBeInTheDocument()
    expect(screen.queryByRole("columnheader", { name: "Amount" })).not.toBeInTheDocument()
    expect(screen.queryByText(/EUR/)).not.toBeInTheDocument()
    expect(screen.getByText("1.5M tokens")).toBeInTheDocument()
  })

  it("says so when the month is empty", async () => {
    setup(
      { currency: "EUR", gating: false },
      { ...USAGE, total: 0, daily: [], meters: [], projects: [] },
    )
    expect(await screen.findByText("No usage in this month.")).toBeInTheDocument()
  })

  it("disables Next on the current month and requests the prior month on Previous", async () => {
    setup(WALLET)
    await screen.findByTestId("usage-chart")
    expect(screen.getByRole("button", { name: "Next month" })).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: "Previous month" }))
    await screen.findByRole("button", { name: "Next month", hidden: false })
    await vi.waitFor(() =>
      expect(http.requests.some((r) => r.url.includes(`month=${prior}`))).toBe(true),
    )
    expect(within(document.body).getByRole("button", { name: "Next month" })).toBeEnabled()
  })
})
