/**
 * The workdir browser turns a flat listing of paths into a tree, and turns a
 * produced `.nc` file into a network on demand. What is pinned here is the
 * nesting, that only network files offer Promote, that firing it sends the path
 * and the run it came from, that a live mount keeps polling, and the empty state.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { WorkdirTree } from "./WorkdirTree"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const RUN_ID = "22222222-2222-2222-2222-222222222222"
const WORKDIR = `/api/v1/projects/${PROJECT_ID}/workdir`
const PROMOTE = `/api/v1/projects/${PROJECT_ID}/promote`

let http: FetchStub

const mount = (props: { live?: boolean; runId?: string; openDiff?: (path: string) => void } = {}) => {
  const client = testQueryClient()
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <WorkdirTree projectId={PROJECT_ID} {...props} />
    </Wrapper>,
  )
  return client
}

beforeEach(() => {
  vi.clearAllMocks()
  http = stubFetch()
})

afterEach(() => {
  vi.useRealTimers()
})

describe("WorkdirTree", () => {
  it("nests a flat listing into directories and files", async () => {
    http.route(WORKDIR, {
      files: [
        { path: "config/config.yaml", size: 100 },
        { path: "results/networks/base.nc", size: 2048 },
      ],
    })
    mount()
    // Directory segments and the leaf basenames all render.
    expect(await screen.findByText("config")).toBeInTheDocument()
    expect(screen.getByText("results")).toBeInTheDocument()
    expect(screen.getByText("networks")).toBeInTheDocument()
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.getByText("base.nc")).toBeInTheDocument()
  })

  it("offers Promote only on network files and passes the path and run id", async () => {
    http.route(WORKDIR, {
      files: [
        { path: "results/base.nc", size: 2048 },
        { path: "results/base.h5", size: 2048 },
        { path: "results/base.xlsx", size: 2048 },
        { path: "config.yaml", size: 100 },
      ],
    })
    http.route(PROMOTE, { id: "net-1" })
    mount({ runId: RUN_ID })

    // The yaml file has no Promote, the three network formats all do.
    const promotes = await screen.findAllByRole("button", { name: "Promote" })
    expect(promotes).toHaveLength(3)

    // Rows sort by basename, so base.nc's Promote sits between the others.
    const row = screen.getByTitle("results/base.nc")
    await userEvent.click(within(row).getByRole("button", { name: "Promote" }))
    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === PROMOTE)
      expect(post?.body).toMatchObject({ path: "results/base.nc", run_id: RUN_ID })
    })
  })

  it("omits the run id when mounted without one", async () => {
    http.route(WORKDIR, { files: [{ path: "base.nc", size: 10 }] })
    http.route(PROMOTE, { id: "net-1" })
    mount()

    await userEvent.click(await screen.findByRole("button", { name: "Promote" }))
    await waitFor(() => {
      const post = http.requests.find((r) => r.method === "POST" && r.path === PROMOTE)
      expect(post?.body).toEqual({ path: "base.nc" })
    })
  })

  it("keeps polling the listing in live mode", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route(WORKDIR, { files: [{ path: "base.nc", size: 10 }] })
    mount({ live: true })

    await vi.waitFor(() => expect(http.requests.some((r) => r.path === WORKDIR)).toBe(true))
    const before = http.requests.filter((r) => r.path === WORKDIR).length
    await vi.advanceTimersByTimeAsync(5000)
    expect(http.requests.filter((r) => r.path === WORKDIR).length).toBeGreaterThan(before)
  })

  it("offers the diff action on listed files and fires openDiff with the path", async () => {
    http.route(WORKDIR, {
      files: [
        { path: "config/config.yaml", size: 100 },
        { path: "results/base.nc", size: 2048 },
      ],
    })
    const openDiff = vi.fn()
    mount({ openDiff })

    // The workdir is the checkout, so every listed file carries a diff button.
    const diffs = await screen.findAllByRole("button", { name: /^Diff / })
    expect(diffs).toHaveLength(2)

    await userEvent.click(diffs[0])
    expect(openDiff).toHaveBeenCalledWith("config/config.yaml")
  })

  it("omits the diff action when no openDiff is wired", async () => {
    http.route(WORKDIR, { files: [{ path: "config.yaml", size: 10 }] })
    mount()
    await screen.findByText("config.yaml")
    expect(screen.queryByRole("button", { name: /^Diff / })).not.toBeInTheDocument()
  })

  it("shows an empty state for a project with no files", async () => {
    http.route(WORKDIR, { files: [] })
    mount()
    expect(await screen.findByText(/no files yet/i)).toBeInTheDocument()
  })
})
