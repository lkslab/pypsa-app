/**
 * The slash menu, editor-native. A "/" at line start filters a section command and
 * a chart and a metric per statistic, and picking one drops a fence or a heading
 * into the text where the parser will find it.
 *
 * No "Text" command: in a text editor, prose needs no command to type.
 */
import type { CompletionContext, CompletionResult } from "@codemirror/autocomplete"
import { STATISTICS, newChartBlock, newKpiBlock, statisticLabel } from "./blocks"
import { serializeFence } from "./source"

/** A space is legal, most labels being two words. 24 is the old menu's MAX_QUERY. */
const QUERY = /\/[\w -]{0,24}/

/**
 * A fence lands with a blank line after it, which is not cosmetic: accepting only
 * replaces the "/query", so anything already on that line would otherwise end up on
 * the closing ``` and stop it closing the fence. scanDocument then reads forward to
 * the next fence's ``` and every block in between disappears from the save.
 */
const block = (fence: string) => fence + "\n\n"

/** The blocks arrive configured enough to draw, as the old menu's picks did. */
const COMMANDS: { label: string; search: string; apply: string }[] = [
  { label: "Section", search: "Section", apply: "## New section" },
  ...STATISTICS.flatMap((statistic) => {
    const label = statisticLabel(statistic)
    return [
      {
        label: `Chart · ${label}`,
        search: `Chart · ${label} ${statistic}`,
        apply: block(serializeFence(newChartBlock({ statistic, viz: "bar" }))),
      },
      {
        label: `Metric · ${label}`,
        search: `Metric · ${label} ${statistic}`,
        apply: block(serializeFence(newKpiBlock({ statistic, title: label }))),
      },
    ]
  }),
]

/**
 * Substring, not fuzzy: over these labels "cap" subsequence-matches nearly
 * everything, which reads as no filtering at all. Same reasoning the old menu
 * documented. The statistic name is matched too, so "/energy_balance" finds what
 * "/energy b" finds.
 *
 * With spaces legal in the query, the line-start anchor is the only thing keeping
 * prose out of the menu and the length bound the only thing keeping a paragraph
 * from being a query.
 */
export function slashSource(context: CompletionContext): CompletionResult | null {
  const line = context.state.doc.lineAt(context.pos)
  const match = context.matchBefore(QUERY)
  if (!match || match.from !== line.from) return null
  const query = context.state.sliceDoc(match.from + 1, context.pos).toLowerCase()
  const options = COMMANDS.filter((c) => c.search.toLowerCase().includes(query))
  if (!options.length) return null
  return { from: match.from, options, filter: false }
}
