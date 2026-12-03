/** What an Adjust targets, and its chat message format per surface. */
export type AdjustTarget =
  | { surface: "chat"; chartId: string }
  | { surface: "board"; board: string; scopeId: string; boardName: string; entryId: string }
  | { surface: "report"; report: string; reportName: string; chart: number }

export function adjustMessage(target: AdjustTarget, title: string, text: string): string {
  switch (target.surface) {
    case "chat":
      return `Adjust the chat chart "${title}" (chart ${target.chartId}): ${text}`
    case "board":
      return `Adjust the figure "${title}" on ${target.boardName} (board ${target.board} ${target.scopeId}, entry ${target.entryId}): ${text}`
    case "report":
      return `Adjust the chart "${title}" in report ${target.reportName} (report ${target.report}, chart ${target.chart}): ${text}`
  }
}
