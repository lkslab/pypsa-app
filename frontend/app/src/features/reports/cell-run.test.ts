import { describe, expect, it } from "vitest"
import type { ReportOutputs } from "@/lib/api/types"
import { bindCells, cellHash } from "./cell-bindings"

function outputs(cells: ReportOutputs["cells"], run: ReportOutputs["run"] = null): ReportOutputs {
  return { cells, run }
}

const STREAM = { output_type: "stream", name: "stdout", text: "hi\n" }
const ERROR = { output_type: "error", ename: "ValueError", evalue: "boom", traceback: ["boom\n"] }

function run(
  overrides: Partial<NonNullable<ReportOutputs["run"]>> = {},
): NonNullable<ReportOutputs["run"]> {
  return {
    state: "running",
    started: "2026-01-01T00:00:00Z",
    finished: null,
    total: 3,
    index: 1,
    reason: null,
    cancelling: false,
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

  // Pinned against the backend's own hash (`_cell_hash` in
  // `services/reports/cell_runs.py`): `hashlib.sha256("x = 1".encode()).hexdigest()`
  // and `hashlib.sha256("π = 3.14".encode()).hexdigest()`, both computed with
  // `uv run python -c ...` in this repo, not hand-derived.
  it("matches the backend's SHA-256 hex for a known ASCII vector", async () => {
    expect(await cellHash("x = 1")).toBe(
      "8ff436def1451285599a1b1ad70800493b8dcafde2912e1a38345633054e4c26",
    )
  })

  it("matches the backend's SHA-256 hex for a known non-ASCII vector", async () => {
    expect(await cellHash("π = 3.14")).toBe(
      "3e1633a686771602c12ce0ef89743b865d5b06344d79fdd2209758ca5f211f0f",
    )
  })

  it("hashes a trailing-newline vector the same as its stripped form", async () => {
    expect(await cellHash("x = 1\n")).toBe(
      "8ff436def1451285599a1b1ad70800493b8dcafde2912e1a38345633054e4c26",
    )
  })
})

describe("bindCells", () => {
  it("binds a hash match with a stream output to done", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", stale: false, outputs: [STREAM] }]))
    expect(result).toEqual([{ state: "done", outputs: [STREAM] }])
  })

  it("binds a hash match with an error output to error", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", stale: false, outputs: [ERROR] }]))
    expect(result[0].state).toBe("error")
  })

  it("binds a stale: true entry stale even on a hash match", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", stale: true, outputs: [STREAM] }]))
    expect(result[0]).toEqual({ state: "stale", outputs: [STREAM] })
  })

  it("binds a hash match with empty outputs to none", () => {
    const result = bindCells(["h1"], outputs([{ hash: "h1", stale: false, outputs: [] }]))
    expect(result[0]).toEqual({ state: "none", outputs: [] })
  })

  it("gives a changed cell (no hash match) its positional entry as stale", () => {
    // The cell's current hash is h1-new, but the sidecar still carries the
    // old h1-old entry at the same document position.
    const result = bindCells(
      ["h1-new"],
      outputs([{ hash: "h1-old", stale: false, outputs: [STREAM] }]),
    )
    expect(result).toEqual([{ state: "stale", outputs: [STREAM] }])
  })

  it("binds a moved cell (same hash, different position) done regardless of position", () => {
    // Two cells; the sidecar lists their entries in the opposite order, as a
    // drag reorder would leave them relative to a document that hasn't
    // re-run since.
    const result = bindCells(
      ["h2", "h1"],
      outputs([
        { hash: "h1", stale: false, outputs: [STREAM] },
        { hash: "h2", stale: false, outputs: [ERROR] },
      ]),
    )
    expect(result[0]).toEqual({ state: "error", outputs: [ERROR] })
    expect(result[1]).toEqual({ state: "done", outputs: [STREAM] })
  })

  it("binds duplicate hashes by ordinal, not by first match every time", () => {
    const result = bindCells(
      ["h1", "h1"],
      outputs([
        { hash: "h1", stale: false, outputs: [STREAM] },
        { hash: "h1", stale: false, outputs: [] },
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
          { hash: "h0", stale: false, outputs: [STREAM] },
          { hash: "h1", stale: false, outputs: [] },
          { hash: "h2", stale: false, outputs: [] },
          { hash: "h3", stale: false, outputs: [] },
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
      outputs(
        [{ hash: "h1", stale: false, outputs: [STREAM] }],
        run({ state: "done", total: 1, index: 1 }),
      ),
    )
    expect(result[0].state).toBe("done")
  })

  it("does not let a later hash match's consumed entry double as an earlier cell's positional fallback", () => {
    // Cell 0's hash ("hX") matches nothing; cell 1's hash ("h0") matches the
    // sidecar's only entry, which also happens to sit at position 0 -- the
    // slot cell 0's pass-2 fallback would otherwise have claimed. Pass 1 runs
    // to completion (and marks entry 0 consumed) before pass 2 looks for
    // fallbacks, so cell 0 must see it as already claimed and stay `none`,
    // not reuse it as a stale positional match.
    const result = bindCells(
      ["hX", "h0"],
      outputs([{ hash: "h0", stale: false, outputs: [STREAM] }]),
    )
    expect(result).toEqual([
      { state: "none", outputs: [] },
      { state: "done", outputs: [STREAM] },
    ])
  })

  it("overlays a running run whose total is smaller than the cell count", () => {
    // total(1) < hashes.length(2): only cell 0 falls under the overlay.
    const result = bindCells(
      ["h0", "h1"],
      outputs(
        [
          { hash: "h0", stale: false, outputs: [] },
          { hash: "h1", stale: false, outputs: [] },
        ],
        run({ total: 1, index: 0 }),
      ),
    )
    expect(result[0].state).toBe("running")
    expect(result[1].state).toBe("none")
  })

  it("treats index === total as past the overlay's own range", () => {
    // i(0) < total(1) but index(1) === total(1): nothing is "running" or
    // "queued" under it, so the bound state passes through untouched.
    const result = bindCells(
      ["h0"],
      outputs([{ hash: "h0", stale: false, outputs: [STREAM] }], run({ total: 1, index: 1 })),
    )
    expect(result[0].state).toBe("done")
  })
})
