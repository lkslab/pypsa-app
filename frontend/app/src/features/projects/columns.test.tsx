import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { createdColumn } from "./columns"

describe("createdColumn", () => {
  it("sorts on created_at and renders the date as a DateTime", () => {
    const col = createdColumn<{ created_at: string }>()
    expect(col).toMatchObject({ value: "created", label: "Created", sortField: "created_at" })

    const { container } = render(
      <TooltipProvider>{col.cell({ created_at: "2026-01-01T00:00:00Z" })}</TooltipProvider>,
    )
    expect(container.querySelector("time")).not.toBeNull()
  })

  it("takes a label and class override", () => {
    const col = createdColumn<{ created_at: string }>({
      label: "Started",
      className: "hidden md:table-cell",
    })
    expect(col).toMatchObject({ label: "Started", className: "hidden md:table-cell" })
  })
})
