/** `adjustMessage`: the three exact chat messages the backend family text quotes. */
import { describe, expect, it } from "vitest"
import { adjustMessage } from "./adjust"

describe("adjustMessage", () => {
  it("formats a chat chart", () => {
    expect(adjustMessage({ surface: "chat", chartId: "c1" }, "Capacity", "group by carrier")).toBe(
      'Adjust the chat chart "Capacity" (chart c1): group by carrier',
    )
  })

  it("formats a board figure", () => {
    expect(
      adjustMessage(
        { surface: "board", board: "network", scopeId: "a/b.nc", boardName: "base", entryId: "e1" },
        "Capacity",
        "winter",
      ),
    ).toBe('Adjust the figure "Capacity" on base (board network a/b.nc, entry e1): winter')
  })

  it("formats a report chart", () => {
    expect(
      adjustMessage(
        { surface: "report", report: "q3", reportName: "Q3 review", chart: 2 },
        "Capacity",
        "stack it",
      ),
    ).toBe('Adjust the chart "Capacity" in report Q3 review (report q3, chart 2): stack it')
  })
})
