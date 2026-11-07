/** The strict inline entity ref `:kind{id="..."}`. */
import { formatAttrs, parseAttrs } from "./attrs"

/** A brace body: quoted strings (which may hold `}`) or any non-brace character. */
const BODY = String.raw`(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|[^}"'\n])*`

/** Matches `:kind{BODY}` anywhere; group 1 is the kind, group 2 the body. */
export function entityRefPattern(kinds: readonly string[], flags?: string): RegExp {
  return new RegExp(`:(${kinds.join("|")})\\{(${BODY})\\}`, flags)
}

const anchoredPatterns = new Map<string, RegExp>()

/** The ref at the start of `src`; null unless its attrs carry a non-empty `id`. */
export function parseEntityRef(
  src: string,
  kinds: readonly string[],
): { kind: string; id: string; raw: string } | null {
  const key = kinds.join("|")
  let anchored = anchoredPatterns.get(key)
  if (!anchored) {
    anchored = new RegExp(`^${entityRefPattern(kinds).source}`)
    anchoredPatterns.set(key, anchored)
  }
  const match = anchored.exec(src)
  if (!match) return null
  const id = parseAttrs(match[2]).id
  return id ? { kind: match[1], id, raw: match[0] } : null
}

export function formatEntityRef(kind: string, id: string): string {
  return `:${kind}{${formatAttrs({ id })}}`
}

/** A trailing, half-written ref (`:ru`, `:network{id="a`) at the end of streaming text. */
export function trailingRefPattern(kinds: readonly string[]): RegExp {
  const longest = Math.max(...kinds.map((k) => k.length))
  const partialQuote = String.raw`(?:"(?:\\.|[^"\\\n])*|'(?:\\.|[^'\\\n])*)?`
  return new RegExp(String.raw`(?<!\w):[a-z]{0,${longest}}(?:\{${BODY}${partialQuote})?$`)
}
