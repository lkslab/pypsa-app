/**
 * The seam every in-app table renders through. The one branch worth pinning is
 * the body swap: too small and the virtualizer's fixed-height scroll container
 * would clip a plain list, too large and a non-virtualized body janks.
 */
import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { AppTable, VIRTUALIZE_THRESHOLD } from "./app-table"

interface Row {
  id: string
  name: string
}

const columns = [{ accessorKey: "name", header: "Name" }]

const makeRows = (n: number): Row[] =>
  Array.from({ length: n }, (_, i) => ({ id: String(i), name: `row-${i}` }))

const marker = () => document.querySelector('[data-slot="app-table"]')

describe("AppTable body selection", () => {
  it("renders the plain body at the threshold", () => {
    render(<AppTable<Row> columns={columns} data={makeRows(VIRTUALIZE_THRESHOLD)} />)
    expect(marker()).toHaveAttribute("data-virtualized", "false")
  })

  it("renders the virtualized body above the threshold", () => {
    render(<AppTable<Row> columns={columns} data={makeRows(VIRTUALIZE_THRESHOLD + 1)} height={400} />)
    expect(marker()).toHaveAttribute("data-virtualized", "true")
  })
})
