/** Seam test for the Triggers page over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { components } from "@/lib/api/schema"
import { TriggersPage } from "./TriggersPage"

type Trigger = components["schemas"]["Trigger"]
type BatchRow = components["schemas"]["BatchRow"]
type Settings = components["schemas"]["SettingsOut"]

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

const PR_TRIGGER: Trigger = {
  ...TRIGGER,
  id: 3,
  name: "pr check",
  kind: "pr",
  schedule: null,
  pr_number: 780,
  last_batch: null,
  last_state: null,
}

const PR_BATCH: BatchRow = { ...batch("b-pr", "finished"), trigger_id: 3, pr_number: 780, pr_sha: "0123456789abcdef" }

const SETTINGS: Settings = {
  k: 3,
  threshold: 0.9,
  prices: {
    "claude-sonnet-4-5": { input: 3, output: 15, cache_read: 0.3, cache_write: 3.75 },
    "claude-opus-4-5": null,
  },
  price_roles: { "claude-sonnet-4-5": ["sim"], "claude-opus-4-5": ["judge"] },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/triggers", [TRIGGER, TRIGGER_2])
  http.route("/api/batches", [batch("b-q", "queued"), batch("b-r", "running"), batch("b-f", "finished")])
  http.route("/api/settings", SETTINGS)
  http.route("/api/pr-access", { repo_url: true, repo_token: true })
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

  it("shows exactly the sim and judge price rows and no add or remove control", async () => {
    renderPage()
    await screen.findByLabelText("claude-sonnet-4-5 output")
    expect(screen.getByText("Sim")).toBeInTheDocument()
    expect(screen.getByText("Judge")).toBeInTheDocument()
    expect(screen.getAllByLabelText(/ (input|output|cache-read|cache-write)$/)).toHaveLength(8)
    expect(screen.queryByLabelText("New model name")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /add model|remove/i })).not.toBeInTheDocument()
  })

  it("labels one shared row with both roles", async () => {
    http.route("/api/settings", { ...SETTINGS, prices: { m: null }, price_roles: { m: ["sim", "judge"] } })
    renderPage()
    await screen.findByLabelText("m output")
    expect(screen.getByText("Sim and judge")).toBeInTheDocument()
    expect(screen.getAllByLabelText(/^m /)).toHaveLength(4)
  })

  it("PUTs the price table when the settings are saved", async () => {
    http.route("/api/settings", SETTINGS)
    renderPage()
    const input = await screen.findByLabelText("claude-sonnet-4-5 output")
    await userEvent.clear(input)
    await userEvent.type(input, "20")
    for (const field of ["input", "output", "cache-read", "cache-write"]) {
      await userEvent.type(screen.getByLabelText(`claude-opus-4-5 ${field}`), "1")
    }
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")!
    expect(put.path).toBe("/api/settings")
    expect(put.body).toEqual({
      k: 3,
      threshold: 0.9,
      prices: {
        "claude-sonnet-4-5": { input: 3, output: 20, cache_read: 0.3, cache_write: 3.75 },
        "claude-opus-4-5": { input: 1, output: 1, cache_read: 1, cache_write: 1 },
      },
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

  it("saves k and threshold with an untouched empty price row as null", async () => {
    http.route("/api/settings", SETTINGS)
    renderPage()
    const k = await screen.findByLabelText(/^k /)
    await userEvent.clear(k)
    await userEvent.type(k, "5")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")!.body).toEqual({
      k: 5,
      threshold: 0.9,
      prices: {
        "claude-sonnet-4-5": { input: 3, output: 15, cache_read: 0.3, cache_write: 3.75 },
        "claude-opus-4-5": null,
      },
    })
  })

  it("blocks saving while a price row is partly filled", async () => {
    renderPage()
    const input = await screen.findByLabelText("claude-sonnet-4-5 output")
    await userEvent.type(screen.getByLabelText("claude-opus-4-5 input"), "1")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    expect(await screen.findByText(/price/i, { selector: "[role=alert]" })).toBeInTheDocument()
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
    for (const field of ["output", "cache-read", "cache-write"]) {
      await userEvent.type(screen.getByLabelText(`claude-opus-4-5 ${field}`), "1")
    }
    await userEvent.clear(input)
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
    await userEvent.type(input, "20")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
  })

  describe("pr triggers", () => {
    beforeEach(() => {
      http.route("/api/triggers", [TRIGGER, PR_TRIGGER])
      http.route("/api/batches", [PR_BATCH])
    })

    it("shows PR #N in place of the schedule and PR #N @ sha7 on the batch row", async () => {
      renderPage()
      const table = await screen.findByRole("region", { name: "Triggers" })
      const row = (await within(table).findByText("pr check")).closest("tr")!
      expect(within(row).getByText("PR #780")).toBeInTheDocument()
      const batches = await screen.findByRole("region", { name: "Batches" })
      expect(await within(batches).findByText("PR #780 @ 0123456")).toBeInTheDocument()
    })

    it("shows no notice and enables run when both variables are set", async () => {
      renderPage()
      const run = await screen.findByRole("button", { name: "Run pr check now" })
      await screen.findByText("PR #780")
      expect(screen.queryByText(/TESTBENCH_REPO/)).not.toBeInTheDocument()
      expect(run).toBeEnabled()
    })

    it("names the missing variable and disables run on pr triggers only", async () => {
      http.route("/api/pr-access", { repo_url: true, repo_token: false })
      renderPage()
      const notice = await screen.findByText(/TESTBENCH_REPO_TOKEN/)
      expect(notice).not.toHaveTextContent("TESTBENCH_REPO_URL")
      expect(screen.getByRole("button", { name: "Run pr check now" })).toBeDisabled()
      expect(screen.getByRole("button", { name: "Run regression nightly now" })).toBeEnabled()
    })

    it("names both variables when both are unset", async () => {
      http.route("/api/pr-access", { repo_url: false, repo_token: false })
      renderPage()
      const notice = await screen.findByText(/TESTBENCH_REPO_URL/)
      expect(notice).toHaveTextContent("TESTBENCH_REPO_TOKEN")
    })

    it("creates a pr trigger with pr_number and no cron field", async () => {
      http.route("/api/triggers", [], 200)
      renderPage()
      await userEvent.click(await screen.findByRole("button", { name: "New trigger" }))
      expect(screen.getByLabelText("Schedule (cron)")).toBeInTheDocument()
      await userEvent.click(screen.getByRole("combobox", { name: "Kind" }))
      await userEvent.click(await screen.findByRole("option", { name: "pr" }))
      expect(screen.queryByLabelText("Schedule (cron)")).not.toBeInTheDocument()
      await userEvent.type(screen.getByLabelText("Name"), "new pr")
      await userEvent.type(screen.getByLabelText("PR number"), "42")
      await userEvent.click(screen.getByRole("button", { name: "Save" }))
      await waitFor(() => expect(http.requests.some((r) => r.method === "POST")).toBe(true))
      const post = http.requests.find((r) => r.method === "POST")!
      expect(post.path).toBe("/api/triggers")
      expect(post.body).toMatchObject({ kind: "pr", pr_number: 42, schedule: null })
    })
  })
})
