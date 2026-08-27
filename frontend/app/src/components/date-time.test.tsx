/**
 * Timestamps everywhere in the app go through this component. What matters is
 * the semantic <time> element with the ISO value and the null placeholder.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { formatDate, formatRelative } from "@/lib/format"
import { DateTime } from "./date-time"

const iso = new Date(Date.now() - 3 * 60 * 60 * 1000).toISOString()

const setup = (ui: React.ReactElement) => render(<TooltipProvider>{ui}</TooltipProvider>)

describe("DateTime", () => {
  it("renders a time element with the ISO attribute and relative text", () => {
    const { container } = setup(<DateTime value={iso} />)
    const time = container.querySelector("time")
    expect(time).not.toBeNull()
    expect(time).toHaveAttribute("dateTime", iso)
    expect(time).toHaveTextContent(formatRelative(iso))
  })

  it("renders the absolute variant with the formatted date", () => {
    const { container } = setup(<DateTime value={iso} variant="absolute" />)
    expect(container.querySelector("time")).toHaveTextContent(formatDate(iso))
  })

  it("renders a plain placeholder without tooltip for null", () => {
    const { container } = setup(<DateTime value={null} />)
    expect(screen.getByText("—")).toBeInTheDocument()
    expect(container.querySelector("time")).toBeNull()
    expect(container.querySelector('[data-slot="tooltip-trigger"]')).toBeNull()
  })
})
