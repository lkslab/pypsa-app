/** OutputCard's outer shell is the shared `EmbedCard`. */
import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { SubagentEnvelope } from "./subagent"
import { OutputCard } from "./OutputCard"

const ENVELOPE: SubagentEnvelope = {
  output: { summary: "Solved 3 scenarios.", scenarios: 3 },
  error: null,
  requests: 1,
  input_tokens: 10,
  output_tokens: 5,
}

describe("OutputCard", () => {
  it("carries the shell classes on its root", () => {
    const { container } = render(<OutputCard envelope={ENVELOPE} />)
    expect(container.querySelector("div")).toHaveClass("rounded-lg", "border", "border-border", "bg-card")
  })
})
