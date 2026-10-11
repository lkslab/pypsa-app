/** The report page's chart width classes. */

export type WidthClass = "full" | "2/3" | "1/2" | "1/3"

/** Width classes selectable inside a row, `full` is the only one valid
 * outside one, so it's never listed here. */
export const WIDTH_CLASSES: readonly WidthClass[] = ["2/3", "1/2", "1/3"]
