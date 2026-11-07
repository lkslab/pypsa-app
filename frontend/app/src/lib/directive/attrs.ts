/**
 * Shared `{key="value" flag=raw}` attrs grammar for the known directives and the
 * unknown-directive fallback. A value is double-quoted, or single-quoted when it
 * holds a `"` (the JSON attrs of a chart), escaping `\`, the quote in use and newline,
 * the same rule as the backend's `chart_directive`. `parseAttrs` accepts either quote and
 * bare unquoted tokens, but `formatAttrs` never produces bare ones, so a round trip
 * always re-quotes even when the value itself is unchanged.
 */

const ATTR_PATTERN = /([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|(\S*))/g

function unescapeValue(raw: string): string {
  return raw.replace(/\\(.)/g, (_match, char: string) => (char === "n" ? "\n" : char))
}

function quoteValue(raw: string): string {
  const quote = raw.includes('"') ? "'" : '"'
  const escaped = raw
    .replace(/[\\\n]/g, (char) => (char === "\n" ? "\\n" : "\\\\"))
    .replaceAll(quote, `\\${quote}`)
  return `${quote}${escaped}${quote}`
}

/** Parse `{...}` brace content (without the braces) into an attrs record. */
export function parseAttrs(src: string): Record<string, string> {
  const attrs: Record<string, string> = {}
  for (const match of src.matchAll(ATTR_PATTERN)) {
    const [, key, double, single, bare] = match
    const quoted = double ?? single
    attrs[key] = quoted !== undefined ? unescapeValue(quoted) : bare
  }
  return attrs
}

/** Serialize an attrs record back to brace content, always quoted. */
export function formatAttrs(attrs: Record<string, string>): string {
  return Object.entries(attrs)
    .map(([key, value]) => `${key}=${quoteValue(value)}`)
    .join(" ")
}
