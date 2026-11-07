/** The leaf line `::name{...}`, or bare `::name`, alone on its line. */
import { formatAttrs, parseAttrs } from "./attrs"

export const LEAF_LINE = /^::([A-Za-z][\w-]*)(?:\{([^\n]*)\})?[ \t]*(?:\n|$)/

/** The directive at the start of `text` (trailing whitespace allowed), null for anything else. */
export function parseLeafLine(
  text: string,
): { name: string; attrs: Record<string, string>; raw: string } | null {
  const line = text.trim()
  const match = LEAF_LINE.exec(line)
  if (!match || match[0].length !== line.length) return null
  return { name: match[1], attrs: parseAttrs(match[2] ?? ""), raw: line }
}

/** `::name{...}` with every value re-quoted, a bare `::name` without attrs. */
export function formatLeafLine(name: string, attrs: Record<string, string>): string {
  const formatted = formatAttrs(attrs)
  return formatted ? `::${name}{${formatted}}` : `::${name}`
}
