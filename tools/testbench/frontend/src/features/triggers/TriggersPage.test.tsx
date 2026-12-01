/** Seam test for the Triggers page over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { components } from "@/lib/api/schema"
import { TriggersPage } from "./TriggersPage"

type Trigger = components["schemas"]["Trigger"]
type BatchRow = components["schemas"]["BatchRow"]
type Settings = components["schemas"]["Settings"]

const TRIGGER: Trigger = {
  id: 1,
  name: "regression nightly",
  kind: "schedule",
  schedule: "0 2 * * *",
  kinds: null,
  tier: "regression",
  only_names: null,
  trials: null,
  until: "bundle",
  reuse: true,
  aa: false,
  token_cap: null,
  eur_cap: 5,
  enabled: false,
  last_batch: "b-old",
  last_state: "finished",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const TRIGGER_2: Trigger = {
  ...TRIGGER,
  id: 2,
  name: "capability weekly",
  schedule: "0 3 * * 0",
  tier: "capability",
  trials: 1,
  eur_cap: null,
  last_batch: null,
  last_state: null,
}

function batch(id: string, state: BatchRow["state"]): BatchRow {
  return {
    batch: id,
    trigger_id: 1,
    state,
    reason: null,
    exit_code: null,
    stderr_tail: null,
    aa: false,
    queued_at: "2026-01-01T00:00:00Z",
    started_at: "2026-01-01T00:00:00Z",
    finished_at: null,
    manifest: null,
  }
}

const SETTINGS: Settings = {
  k: 3,
  threshold: 0.9,
  prices: { "claude-sonnet-4-5": { input: 3, output: 15, cache_read: 0.3, cache_write: 3.75 } },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/triggers", [TRIGGER, TRIGGER_2])
  http.route("/api/batches", [batch("b-q", "queued"), batch("b-r", "running"), batch("b-f", "finished")])
  http.route("/api/settings", SETTINGS)
})

function renderPage() {
  const Wrapper = wrapper(testQueryClient(), ["/triggers"])
  render(
    <Wrapper>
      <TriggersPage />
    </Wrapper>,
  )
}

describe("TriggersPage", () => {
  it("lists the seeded triggers with their last batch and state", async () => {
    renderPage()
    const table = await screen.findByRole("region", { name: "Triggers" })
    const row = (await within(table).findByText("regression nightly")).closest("tr")!
    expect(within(row).getByText("0 2 * * *")).toBeInTheDocument()
    expect(within(row).getByText("b-old")).toBeInTheDocument()
    expect(within(row).getByText("finished")).toBeInTheDocument()
    expect(within(table).getByText("capability weekly")).toBeInTheDocument()
  })

  it("sends a PUT with enabled when the toggle is clicked", async () => {
    http.route("/api/triggers/1", { ...TRIGGER, enabled: true })
    renderPage()
    await userEvent.click(await screen.findByRole("switch", { name: "Enable regression nightly" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")!
    expect(put.path).toBe("/api/triggers/1")
    expect(put.body).toMatchObject({ name: "regression nightly", enabled: true })
  })

  it("posts run now and shows the queued row", async () => {
    http.route("/api/triggers/1/run", batch("b-new", "queued"), 202)
    renderPage()
    const button = await screen.findByRole("button", { name: "Run regression nightly now" })
    // The batch list the post invalidates now includes the new row.
    http.route("/api/batches", [batch("b-new", "queued")])
    await userEvent.click(button)
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === "/api/triggers/1/run")).toBe(true),
    )
    expect(await screen.findByText("b-new")).toBeInTheDocument()
  })

  it("offers cancel on queued and running batches only", async () => {
    renderPage()
    await screen.findByText("b-q")
    expect(screen.getByRole("button", { name: "Cancel batch b-q" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Cancel batch b-r" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Cancel batch b-f" })).not.toBeInTheDocument()
  })

  it("PUTs the price table when the settings are saved", async () => {
    http.route("/api/settings", SETTINGS)
    renderPage()
    const input = await screen.findByLabelText("claude-sonnet-4-5 output")
    await userEvent.clear(input)
    await userEvent.type(input, "20")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")!
    expect(put.path).toBe("/api/settings")
    expect(put.body).toEqual({
      k: 3,
      threshold: 0.9,
      prices: { "claude-sonnet-4-5": { input: 3, output: 20, cache_read: 0.3, cache_write: 3.75 } },
    })
  })

  it("refetches the trigger rows after a batch is cancelled", async () => {
    http.route("/api/batches/b-q/cancel", batch("b-q", "cancelled" as BatchRow["state"]))
    renderPage()
    await userEvent.click(await screen.findByRole("button", { name: "Cancel batch b-q" }))
    const posted = http.requests.findIndex((r) => r.method === "POST" && r.path === "/api/batches/b-q/cancel")
    await waitFor(() =>
      expect(http.requests.slice(posted).some((r) => r.method === "GET" && r.path === "/api/triggers")).toBe(true),
    )
  })

  it("shows the error when the batch list fails to load", async () => {
    http.route("/api/batches", { detail: "batches broke" }, 500)
    renderPage()
    expect(await screen.findByText("batches broke")).toBeInTheDocument()
    expect(screen.queryByText("Loading batches…")).not.toBeInTheDocument()
  })

  it("blocks saving while a price cell is empty", async () => {
    renderPage()
    const input = await screen.findByLabelText("claude-sonnet-4-5 output")
    await userEvent.clear(input)
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    expect(await screen.findByText(/price/i, { selector: "[role=alert]" })).toBeInTheDocument()
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
    await userEvent.type(input, "20")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
  })
})
