/**
 * Shared `{key="value" flag=raw}` attrs grammar for the known directives and the
 * unknown-directive fallback. Escaping covers exactly `\`, `"` and newline, the only
 * characters that could break the quoted value or the single-line directive. `parseAttrs`
 * accepts bare unquoted tokens, but `formatAttrs` never produces them, so a round trip
 * always re-quotes even when the value itself is unchanged.
 */

const ATTR_PATTERN = /([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|(\S*))/g
const ESCAPE_TARGET = /[\\"\n]/g
const UNESCAPE_TARGET = /\\([\\"n])/g

function unescapeValue(raw: string): string {
  return raw.replace(UNESCAPE_TARGET, (_match, char: string) => (char === "n" ? "\n" : char))
}

function escapeValue(raw: string): string {
  return raw.replace(ESCAPE_TARGET, char => (char === "\n" ? "\\n" : `\\${char}`))
}

/** Parse `{...}` brace content (without the braces) into an attrs record. */
export function parseAttrs(src: string): Record<string, string> {
  const attrs: Record<string, string> = {}
  for (const match of src.matchAll(ATTR_PATTERN)) {
    const [, key, quoted, unquoted] = match
    attrs[key] = quoted !== undefined ? unescapeValue(quoted) : unquoted
  }
  return attrs
}

/** Serialize an attrs record back to brace content, always double-quoted. */
export function formatAttrs(attrs: Record<string, string>): string {
  return Object.entries(attrs)
    .map(([key, value]) => `${key}="${escapeValue(value)}"`)
    .join(" ")
}
