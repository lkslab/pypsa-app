/**
 * The batcher's whole point is that N blocks mounting cost one task, so what is
 * checked here is the coalescing and the per-key demultiplexing — including the
 * case where one spec failed and the rest did not.
 */
import { beforeEach, describe, expect, it, vi } from "vitest"
import { fetchStat, type TightFrame } from "./stat-batcher"

const runTask = vi.fn()
vi.mock("@/lib/api/tasks", () => ({ runTask: (...args: unknown[]) => runTask(...args) }))

const post = vi.fn()
vi.mock("@/lib/api/client", () => ({
  api: { POST: (...args: unknown[]) => post(...args) },
  unwrap: (r: unknown) => r,
}))

const frame = (value: number): TightFrame => ({
  index: [["coal"]],
  columns: [["value"]],
  data: [[value]],
  columns_kind: "category",
})

/** Stand in for runTask: capture the queued request, answer with `data`. */
const answers = (data: Record<string, { ok?: TightFrame; error?: string }>) =>
  runTask.mockImplementation(async (_label: string, queue: () => Promise<unknown>) => {
    await queue()
    return { data }
  })

beforeEach(() => {
  runTask.mockReset()
  post.mockReset()
  post.mockResolvedValue({})
})

const specsOf = (call: number) =>
  (post.mock.calls[call][1] as { body: { specs: { statistic: string }[] } }).body.specs

describe("fetchStat", () => {
  it("coalesces same-tick calls into one task and resolves each caller", async () => {
    answers({ "0": { ok: frame(1) }, "1": { ok: frame(2) } })

    const both = Promise.all([
      fetchStat(["n1"], "capex"),
      fetchStat(["n1"], "opex", { groupby: ["carrier"] }),
    ])

    const [first, second] = await both
    expect(runTask).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledTimes(1)
    expect(specsOf(0).map((s) => s.statistic)).toEqual(["capex", "opex"])
    expect(first.data).toEqual([[1]])
    expect(second.data).toEqual([[2]])
  })

  it("sends one task per set of networks, since a batch loads one set of files", async () => {
    answers({ "0": { ok: frame(1) } })

    await Promise.all([fetchStat(["n1"], "capex"), fetchStat(["n2"], "capex")])

    expect(runTask).toHaveBeenCalledTimes(2)
  })

  it("starts a fresh batch for a later tick", async () => {
    answers({ "0": { ok: frame(1) } })

    await fetchStat(["n1"], "capex")
    await fetchStat(["n1"], "opex")

    expect(runTask).toHaveBeenCalledTimes(2)
  })

  it("fails only the spec the server could not answer", async () => {
    answers({ "0": { ok: frame(1) }, "1": { error: "no such groupby" } })

    const good = fetchStat(["n1"], "capex")
    const bad = fetchStat(["n1"], "opex")

    await expect(good).resolves.toMatchObject({ data: [[1]] })
    await expect(bad).rejects.toThrow("no such groupby")
  })

  it("rejects a caller the server said nothing about", async () => {
    answers({ "0": { ok: frame(1) } })

    const good = fetchStat(["n1"], "capex")
    const missing = fetchStat(["n1"], "opex")

    await expect(good).resolves.toBeDefined()
    await expect(missing).rejects.toThrow("no data")
  })

  it("fails every caller in a batch whose task failed", async () => {
    runTask.mockRejectedValue(new Error("Task failed"))

    const first = fetchStat(["n1"], "capex")
    const second = fetchStat(["n1"], "opex")

    await expect(first).rejects.toThrow("Task failed")
    await expect(second).rejects.toThrow("Task failed")
  })

  it("splits a batch larger than the backend's cap across tasks", async () => {
    answers(Object.fromEntries(Array.from({ length: 30 }, (_, i) => [String(i), { ok: frame(i) }])))

    const all = Array.from({ length: 31 }, () => fetchStat(["n1"], "capex"))
    await Promise.allSettled(all)

    expect(runTask).toHaveBeenCalledTimes(2)
    expect(specsOf(0)).toHaveLength(30)
    expect(specsOf(1)).toHaveLength(1)
  })
})
