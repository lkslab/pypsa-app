import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { topicIcon } from "./topic-icon"
import { GenericTopicIcon } from "./topic-icons"

// The bundled topic cards live in the knowledge checkout, which CI does not
// have, so their slugs are pinned here.
const slugs = [
  "asset-cost-benefit",
  "capacity-expansion",
  "carbon-management",
  "clean-procurement",
  "e-fuels",
  "hydrogen-grid",
  "industrial-decarbonisation",
  "locational-electricity-markets",
  "marginal-price-prediction",
  "municipal-heat",
  "security-of-supply",
  "storage-dispatch",
  "transmission-planning",
  "transport-electrification",
]

describe("topicIcon", () => {
  it("covers all 14 bundled topics", () => {
    expect(slugs).toHaveLength(14)
  })

  it.each(slugs)("maps %s to its own icon", (slug) => {
    const Icon = topicIcon(slug)
    expect(Icon).not.toBe(GenericTopicIcon)

    const { container } = render(<Icon />)
    const svg = container.querySelector("svg")!
    expect(svg).toHaveAttribute("aria-hidden", "true")
    expect(svg.querySelectorAll("*").length).toBeGreaterThan(1)
  })

  it("gives every topic a distinct icon", () => {
    expect(new Set(slugs.map(topicIcon)).size).toBe(slugs.length)
  })

  it("renders the generic icon for an unknown slug", () => {
    expect(topicIcon("no-such-topic")).toBe(GenericTopicIcon)
    const Icon = topicIcon("no-such-topic")
    const { container } = render(<Icon className="size-6" />)
    expect(container.querySelector("svg")).toHaveClass("size-6")
  })
})
