/** The admin Usage tab: totals, per-user table ordered by spend, balance tone, and the Wallet shortcut. */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { AdminUsageResponse } from "@/lib/api/types"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/stores/dialogs"
import { currentUtcMonth } from "@/features/usage"
import { UsageTab } from "./UsageTab"
import "@/test/jsdom-shims"

vi.mock("@/components/chart", () => ({
  EChart: () => <div data-testid="usage-chart" />,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useDialogStore.getState().close()
})

const USAGE: AdminUsageResponse = {
  currency: "EUR",
  month: currentUtcMonth(),
  first_month: currentUtcMonth(),
  priced: true,
  total: 9_000_000,
  outstanding_credit: 4_000_000,
  daily: [
    {
      day: `${currentUtcMonth()}-01`,
      meter: "llm",
      amount: 1_000_000,
      quantity: 5_100_000,
    },
    {
      day: `${currentUtcMonth()}-02`,
      meter: "llm",
      amount: 500_000,
      quantity: 100_000,
    },
  ],
  users: [
    {
      user_id: "u-small",
      username: "small",
      balance: 3_000_000,
      monthly_credit: null,
      hard_limit: null,
      total: 1_000_000,
      by_meter: { llm: 1_000_000 },
    },
    {
      user_id: "u-big",
      username: "big",
      balance: -2_000_000,
      monthly_credit: 10_000_000,
      hard_limit: true,
      total: 8_000_000,
      by_meter: { llm: 3_000_000, compute: 5_000_000 },
    },
  ],
}

const setup = (usage: AdminUsageResponse = USAGE) => {
  http.route("/api/v1/admin/usage", usage)
  renderApp(<UsageTab />, { stub: http })
}

const rows = async () => (await screen.findAllByRole("row")).slice(1)

describe("UsageTab", () => {
  it("shows the two totals as metric blocks", async () => {
    setup()
    expect(await screen.findByText("Spent, all users")).toBeInTheDocument()
    expect(screen.getByText("9.00 EUR")).toBeInTheDocument()
    expect(screen.getByText("Outstanding credit")).toBeInTheDocument()
    expect(screen.getByText("4.00 EUR")).toBeInTheDocument()
    expect(screen.getByTestId("usage-chart")).toBeInTheDocument()
  })

  it("shows a legend with meter totals under the chart", async () => {
    setup()
    expect(await screen.findByText("1.50 EUR · 5.2M tokens")).toBeInTheDocument()
  })

  it("orders users by spend, highest first, with a none badge for no credit", async () => {
    setup()
    const [first, second] = await rows()
    expect(within(first).getByText("big")).toBeInTheDocument()
    expect(within(first).getByText("10.00 EUR")).toBeInTheDocument()
    expect(within(second).getByText("small")).toBeInTheDocument()
    expect(within(second).getByText("none")).toBeInTheDocument()
  })

  it("labels the meter columns and tones a negative balance destructive", async () => {
    setup()
    const [first] = await rows()
    expect(screen.getByRole("columnheader", { name: "Assistant" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "Compute" })).toBeInTheDocument()
    expect(within(first).getByText("-2.00 EUR")).toHaveClass("text-destructive")
  })

  it("opens the Wallet dialog from the row menu", async () => {
    setup()
    const [first] = await rows()
    await userEvent.click(within(first).getByRole("button", { name: "User actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /wallet/i }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "user-wallet",
      id: "u-big",
      label: "big",
    })
  })

  it("shows the no-prices line instead of the chart when unpriced", async () => {
    setup({ ...USAGE, priced: false })
    expect(await screen.findByText(/No prices are set on this instance/)).toBeInTheDocument()
    expect(screen.queryByTestId("usage-chart")).not.toBeInTheDocument()
  })
})
