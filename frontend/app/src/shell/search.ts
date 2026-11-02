import { commandScore } from "@/lib/command-score"
import type { Command } from "./commands"

/** Group shape the Base UI list consumes. */
export interface CommandGroup {
  value: string
  items: Command[]
}

/**
 * Filter and rank grouped commands for a query, matching cmdk's behavior.
 * Each command is fuzzy-scored over its label plus the group name. Misses
 * drop out, items order by score, and groups by their best item.
 */
export function searchCommandGroups(groups: [string, Command[]][], query: string): CommandGroup[] {
  if (!query) {
    return groups.map(([value, items]) => ({ value, items }))
  }
  return groups
    .map(([value, items]) => {
      const scored = items
        .map((item) => ({ item, score: commandScore(item.label, query, [value]) }))
        .filter(({ score }) => score > 0)
        .sort((a, b) => b.score - a.score)
      return { value, items: scored.map(({ item }) => item), best: scored[0]?.score ?? 0 }
    })
    .filter((group) => group.items.length > 0)
    .sort((a, b) => b.best - a.best)
    .map(({ value, items }) => ({ value, items }))
}
