/** The strings the Results section and the chat share: a figure's DOM id and the Adjust message. */

/** The DOM id a focus request scrolls to. */
export const boardFigureId = (entryId: string) => `board-${entryId}`

/** The chat message an adjustment becomes, the shape the agent's instructions name. */
export const adjustMessage = (title: string, network: string, entryId: string, text: string): string =>
  `Adjust the figure "${title}" on ${network} (results entry ${entryId}): ${text}`
