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

/** The directive with its `caption` attr set to `caption`, unchanged for null; throws when it is not a leaf directive. `title` is never written. */
export function withCaption(directive: string, caption: string | null): string {
  if (caption === null) return directive
  const leaf = parseLeafLine(directive)
  if (!leaf) throw new Error(`withCaption: not a leaf directive: ${directive}`)
  return formatLeafLine(leaf.name, { ...leaf.attrs, caption })
}
