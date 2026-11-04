/** The strings a board and the chat share: a figure's DOM id and the Adjust message. */

/** The DOM id a focus request scrolls to. */
export const boardFigureId = (entryId: string) => `board-${entryId}`;

/** The chat message an adjustment becomes, the shape the agent's instructions name. */
export const adjustMessage = (
  title: string,
  board: string,
  entryId: string,
  text: string,
): string =>
  `Adjust the figure "${title}" on ${board} (board entry ${entryId}): ${text}`;

/** Open-ended starts for an Adjust request, one picked each time the prompt opens. */
export const ADJUST_PLACEHOLDERS = [
  "Only show…",
  "Add detail on…",
  "Change the…",
  "Compare it with…",
  "Zoom in on…",
  "Leave out…",
  "Only the winter weeks",
] as const;
