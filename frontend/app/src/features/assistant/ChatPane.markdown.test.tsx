/** ChatPane tests: ChatPane.markdown.test.tsx. */
import { screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { assistantMessage, setup, installChatPaneLifecycle } from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane markdown", () => {
  it("renders a table and a fenced code block from a persisted text part", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [
              {
                type: "text",
                text: "| Carrier | GW |\n| --- | --- |\n| solar | 12 |\n\n```python\nn.statistics()\n```\n",
              },
            ],
          },
        }),
      ],
    })

    const table = await screen.findByRole("table")
    expect(table.textContent).toContain("solar")
    const code = await screen.findByText(/n\.statistics\(\)/)
    expect(code.closest("pre")).not.toBeNull()
  })

  it("gives a fenced code block a language label and a copy control but no download", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "```python\nn.statistics()\n```\n" }],
          },
        }),
      ],
    })

    const header = await screen.findByText("python")
    expect(header.closest('[data-streamdown="code-block-header"]')).not.toBeNull()
    await waitFor(() =>
      expect(document.querySelector('[data-streamdown="code-block-copy-button"]')).not.toBeNull(),
    )
    expect(document.querySelector('[data-streamdown="code-block-download-button"]')).toBeNull()
  })
})
