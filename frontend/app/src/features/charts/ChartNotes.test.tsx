import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"

import { labelNote } from "@/lib/registry/carriers"

import { ChartNotes } from "./ChartNotes"

const upper = (id: string, dimension: string) => `${dimension}:${id.toUpperCase()}`

describe("labelNote", () => {
  it("labels both dimensions and leaves other braces alone", () => {
    expect(labelNote("{carrier:gas} to {bus_carrier:AC} {x} {other:y}", upper)).toBe(
      "carrier:GAS to bus_carrier:AC {x} {other:y}",
    )
  })
})

describe("ChartNotes", () => {
  it("labels tokens through the label prop", () => {
    render(<ChartNotes notes={["loop at {carrier:gas}"]} label={upper} />)
    expect(screen.getByText("loop at carrier:GAS")).toBeTruthy()
  })

  it("defaults to the display name", () => {
    render(<ChartNotes notes={["{bus_carrier:AC} left out"]} />)
    expect(screen.getByText("Electricity left out")).toBeTruthy()
  })
})
