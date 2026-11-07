import { describe, expect, it } from "vitest"
import type { SourceValuesResponse } from "@/lib/api/types"
import { valuesBranchTable, valuesBusTable } from "./tables"

/** A static bus payload with a carrier column, four rows over buses A and C. */
const busValues: SourceValuesResponse = {
  unit: "MW",
  signed: true,
  time_varying: false,
  members: ["A", "A", "A", "C"],
  component: null,
  carrier: ["wind", "solar", "H2", "wind"],
  steps: null,
  values: [[100, 50, -20, 999]],
}

const branchValuesPayload: SourceValuesResponse = {
  unit: "MW",
  signed: false,
  time_varying: false,
  members: ["L_AB"],
  component: ["Line"],
  carrier: null,
  steps: null,
  values: [[7]],
}

describe("valuesBusTable", () => {
  it("joins members, the carrier column and the requested step's row", () => {
    expect(valuesBusTable(busValues, 0, "AC")).toEqual({
      bus: busValues.members,
      carrier: busValues.carrier,
      value: busValues.values[0],
    })
  })

  it("stamps the fallback carrier on every row when the payload has no carrier column", () => {
    const table = valuesBusTable({ ...busValues, carrier: null }, 0, "AC")
    expect(table.carrier).toEqual(["AC", "AC", "AC", "AC"])
  })

  it("reads the row of a time-varying payload at step k", () => {
    const varying: SourceValuesResponse = {
      ...busValues,
      time_varying: true,
      steps: { start: ["a", "b"], weight: [1, 1] },
      values: [
        [1, 2, 3, 4],
        [5, 6, 7, 8],
      ],
    }
    expect(valuesBusTable(varying, 1, "AC").value).toEqual([5, 6, 7, 8])
  })
})

describe("valuesBranchTable", () => {
  it("joins the component column, members and the row", () => {
    expect(valuesBranchTable(branchValuesPayload, 0)).toEqual({
      component: ["Line"],
      name: ["L_AB"],
      value: [7],
    })
  })

  it("throws for a null component, a bus payload on a branch channel being a contract violation", () => {
    expect(() => valuesBranchTable(busValues, 0)).toThrow()
  })
})
