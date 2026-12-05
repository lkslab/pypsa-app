// DESIGN.md §8: a class string that removes the focus outline must replace it in the same string.
// Checked per string literal and template chunk, so a pair split across two cn() arguments reports.

import type { RuleTester } from "oxlint/plugins-dev"

type RuleModule = Parameters<InstanceType<typeof RuleTester>["run"]>[1]

interface StringNode {
  type: string
  range: [number, number]
  value?: unknown
  regex?: unknown
}

const SUPPRESSORS = new Set(["outline-none", "outline-hidden"])

/** Variants and utility of a class token, splitting on `:` outside `[...]`. */
function parseClass(token: string): { variants: string[]; utility: string } {
  const parts: string[] = []
  let depth = 0
  let start = 0
  for (let i = 0; i < token.length; i++) {
    const c = token[i]
    if (c === "[") depth++
    else if (c === "]") depth = Math.max(0, depth - 1)
    else if (c === ":" && depth === 0) {
      parts.push(token.slice(start, i))
      start = i + 1
    }
  }
  const utility = token.slice(start).replace(/^!/, "")
  return { variants: parts, utility }
}

const isSuppressor = (token: string) => SUPPRESSORS.has(parseClass(token).utility)

// Only a ring width draws a ring: `ring-inset`, `ring-offset-*` and colour tokens do not.
const RING_WIDTH = /^ring(?:-(?:\d+(?:\.\d+)?|\[(?:length:)?\d[^\]]*\]))?$/
// In Tailwind v4 `outline-none`/`outline-hidden` set `--tw-outline-style: none`, which a width
// token like `outline-2` reuses, so only an explicit style brings the outline back.
const OUTLINE_STYLES = new Set([
  "outline-solid",
  "outline-dashed",
  "outline-dotted",
  "outline-double",
])

function isReplacement(token: string): boolean {
  const { variants, utility } = parseClass(token)
  if (variants.at(-1) !== "focus-visible") return false
  if (RING_WIDTH.test(utility)) return utility !== "ring-0"
  return OUTLINE_STYLES.has(utility)
}

export const focusPairing: RuleModule = {
  meta: { type: "problem", schema: [] },
  create(context) {
    const { sourceCode } = context

    function check(node: StringNode, text: string): void {
      const tokens = [...text.matchAll(/\S+/g)]
      const suppressor = tokens.find((m) => isSuppressor(m[0]))
      if (!suppressor || tokens.some((m) => isReplacement(m[0]))) return
      const cls = suppressor[0]
      const source = sourceCode.getText(node)
      // Same offset logic as banned-classes: an escaped class has no verbatim source, so the
      // whole literal is flagged.
      const found = source.indexOf(cls, suppressor.index)
      const [from, to] =
        found < 0 ? node.range : [node.range[0] + found, node.range[0] + found + cls.length]
      context.report({
        message: `"${cls}" needs a focus-visible ring width (ring-<n>) or outline style (outline-solid) on the same element (focus-pairing): DESIGN.md §8, the focus indicator is never removed without a replacement`,
        loc: { start: sourceCode.getLocFromIndex(from), end: sourceCode.getLocFromIndex(to) },
      })
    }

    return {
      Literal(node: StringNode) {
        if (node.regex || typeof node.value !== "string") return
        check(node, node.value)
      },
      TemplateElement(node: StringNode) {
        const { cooked } = node.value as { cooked?: string | null }
        if (typeof cooked !== "string") return
        check(node, cooked)
      },
    }
  },
}
