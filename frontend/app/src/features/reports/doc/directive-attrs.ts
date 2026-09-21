/**
 * The `{key="value" flag=raw}` brace content every directive carries. One
 * grammar, shared by the known directives (`plotDirective`, `figureDirective`)
 * and the unknown-directive fallback, so a value with a literal quote or
 * backslash survives a parse/serialize round trip byte-for-byte.
 *
 * Values are double-quoted with `\"`/`\\`/`\n` escapes on the way out; bare
 * (unquoted) tokens are accepted on the way in but are never produced on
 * serialize. Key order is insertion order throughout.
 *
 * Escaping is symmetric over exactly `\`, `"` and newline - the only three
 * characters that would otherwise break out of the quoted value or the
 * single-line directive it lives on. Parsing leaves any other `\X` sequence
 * a value happens to contain (e.g. a hand-typed `\t`) intact rather than
 * stripping the backslash. The *value* survives that round trip, but its
 * serialized *bytes* do not stay put: a bare backslash is still a backslash,
 * so formatAttrs re-escapes it like any other on the next save (`\t`
 * becomes `\\t`) - the text reads the same, it just normalizes its own
 * escaping the first time it's written back out.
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
