import { describe, expect, it } from "vitest"
import type { ReportOutputs } from "@/lib/api/client"
import { bindCells, cellHash } from "./cell-bindings"

function outputs(cells: ReportOutputs["cells"], run: ReportOutputs["run"] = null): ReportOutputs {
  return { cells, run }
}

const STREAM = { output_type: "stream", name: "stdout", text: "hi\n" }
const ERROR = { output_type: "error", ename: "ValueError", evalue: "boom", traceback: ["boom\n"] }

function run(overrides: Partial<NonNullable<ReportOutputs["run"]>> = {}): NonNullable<ReportOutputs["run"]> {
  return {
    state: "running",
    started: "2026-01-01T00:00:00Z",
    finished: null,
    total: 3,
    index: 1,
    reason: null,
    ...overrides,
  }
}

describe("cellHash", () => {
  it("hashes the code text as SHA-256 hex", async () => {
    const hash = await cellHash("x = 1")
    expect(hash).toMatch(/^[0-9a-f]{64}$/)
  })

  it("strips exactly one trailing newline, not a full trimEnd", async () => {
    const withNewline = await cellHash("x = 1\n")
    const without = await cellHash("x = 1")
    expect(withNewline).toBe(without)

    // Two trailing newlines: only the last is stripped, so this must differ
    // from the single-newline (and no-newline) hash above.
    const twoNewlines = await cellHash("x = 1\n\n")
    expect(twoNewlines).not.toBe(without)
  })

  it("hashes distinct code to distinct hashes", async () => {
    const a = await cellHash("x = 1")
    const b = await cellHash("x = 2")
    expect(a).not.toBe(b)
  })
})

describe("bindCells", () => {
  it("binds a hash match with a stream output to done", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", outputs: [STREAM] }]))
    expect(result).toEqual([{ state: "done", outputs: [STREAM] }])
  })

  it("binds a hash match with an error output to error", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", outputs: [ERROR] }]))
    expect(result[0].state).toBe("error")
  })

  it("binds a hash match with empty outputs to none", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", outputs: [] }]))
    expect(result[0]).toEqual({ state: "none", outputs: [] })
  })

  it("gives a changed cell (no hash match) its positional entry as stale", () => {
    // The cell's current hash is h1-new, but the sidecar still carries the
    // old h1-old entry at the same document position.
    const result = bindCells(["h1-new"], outputs([{ hash: "h1-old", outputs: [STREAM] }]))
    expect(result).toEqual([{ state: "stale", outputs: [STREAM] }])
  })

  it("binds a moved cell (same hash, different position) done regardless of position", () => {
    // Two cells; the sidecar lists their entries in the opposite order, as a
    // drag reorder would leave them relative to a document that hasn't
    // re-run since.
    const result = bindCells(
      ["h2", "h1"],
      outputs([
        { hash: "h1", outputs: [STREAM] },
        { hash: "h2", outputs: [ERROR] },
      ]),
    )
    expect(result[0]).toEqual({ state: "error", outputs: [ERROR] })
    expect(result[1]).toEqual({ state: "done", outputs: [STREAM] })
  })

  it("binds duplicate hashes by ordinal, not by first match every time", () => {
    const result = bindCells(
      ["h1", "h1"],
      outputs([
        { hash: "h1", outputs: [STREAM] },
        { hash: "h1", outputs: [] },
      ]),
    )
    expect(result[0]).toEqual({ state: "done", outputs: [STREAM] })
    expect(result[1]).toEqual({ state: "none", outputs: [] })
  })

  it("gives a cell with no hash match and no positional entry none", () => {
    const result = bindCells(["h1"], outputs([]))
    expect(result[0]).toEqual({ state: "none", outputs: [] })
  })

  it("returns none for every cell when there is no run yet", () => {
    expect(bindCells(["h1", "h2"], undefined)).toEqual([
      { state: "none", outputs: [] },
      { state: "none", outputs: [] },
    ])
  })

  it("overlays a running run: done before the index, running at it, queued after", () => {
    const result = bindCells(
      ["h0", "h1", "h2", "h3"],
      outputs(
        [
          { hash: "h0", outputs: [STREAM] },
          { hash: "h1", outputs: [] },
          { hash: "h2", outputs: [] },
          { hash: "h3", outputs: [] },
        ],
        run({ total: 3, index: 1 }),
      ),
    )
    // i=0 < index(1): keeps its bound state (done, from the stream output).
    expect(result[0].state).toBe("done")
    // i=1 === index: running.
    expect(result[1].state).toBe("running")
    // i=2 > index, i < total(3): queued.
    expect(result[2].state).toBe("queued")
    // i=3 >= total(3): untouched by the overlay.
    expect(result[3].state).toBe("none")
  })

  it("does not overlay a run that isn't running", () => {
    const result = bindCells(
      ["h1"],
      outputs([{ hash: "h1", outputs: [STREAM] }], run({ state: "done", total: 1, index: 1 })),
    )
    expect(result[0].state).toBe("done")
  })
})
