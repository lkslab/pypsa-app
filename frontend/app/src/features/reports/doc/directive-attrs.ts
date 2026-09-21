/**
 * The `{key="value" flag=raw}` brace content every directive carries. One
 * grammar, shared by the known directives (`plotDirective`, `figureDirective`)
 * and the unknown-directive fallback, so a value with a literal quote or
 * backslash survives a parse/serialize round trip byte-for-byte.
 *
 * Values are double-quoted with `\"`/`\\` escapes on the way out; bare
 * (unquoted) tokens are accepted on the way in but are never produced on
 * serialize. Key order is insertion order throughout.
 */

const ATTR_PATTERN = /([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|(\S*))/g

function unescapeValue(raw: string): string {
  return raw.replace(/\\(.)/g, "$1")
}

function escapeValue(raw: string): string {
  return raw.replace(/\\/g, "\\\\").replace(/"/g, '\\"')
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
