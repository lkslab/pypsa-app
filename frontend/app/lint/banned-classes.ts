// Typographic DESIGN.md bans that @shadcn/lint lacks, checked per string literal and template chunk.

import type { RuleTester } from "oxlint/plugins-dev"

type RuleModule = Parameters<InstanceType<typeof RuleTester>["run"]>[1]

export const BANS = {
  uppercase: {
    pattern: /\buppercase\b/g,
    reason: "sentence case everywhere, no ALL CAPS",
  },
  shadow: {
    pattern: /\bshadow-(md|lg|xl|2xl)\b/g,
    reason: "only floating layers cast shadows, through --shadow-overlay",
  },
  "font-bold": {
    pattern: /\bfont-bold\b/g,
    reason: "titles use font-semibold, font-bold is for the auth pages",
  },
  "text-size": {
    pattern: /\btext-(base|lg|xl)\b/g,
    reason: "chrome text stays at the small sizes, larger sizes are for reports",
  },
  "text-display": {
    pattern: /\btext-[3-9]xl\b/g,
    reason: "no display sizes, text-2xl is the largest",
  },
  "rounded-size": {
    pattern: /\brounded-(xl|[2-9]xl)\b/g,
    reason: "feature code uses the sanctioned radii, larger ones belong to ui/",
  },
  "rounded-bare": {
    pattern: /(^|\s)rounded(?=\s|$)/g,
    reason: "name the radius, such as rounded-md",
  },
  breakpoint: {
    pattern: /\b(sm|xl|2xl):[a-z-]\S*/g,
    reason: "only the md and lg breakpoints exist",
  },
  "z-index": {
    pattern: /(?<![\w-])-?z-(\d+|\[[^\]\s]*\])(?![\w-])/g,
    reason: "use the named scale z-raised, z-sticky, z-pinned, z-overlay (DESIGN.md §1)",
  },
} as const

export type BanName = keyof typeof BANS

interface StringNode {
  type: string
  range: [number, number]
  value?: unknown
  regex?: unknown
}

export const bannedClasses: RuleModule = {
  meta: {
    type: "problem",
    schema: [
      {
        type: "object",
        properties: {
          allow: { type: "array", items: { enum: Object.keys(BANS) }, uniqueItems: true },
        },
        additionalProperties: false,
      },
    ],
  },
  create(context) {
    const allow = new Set<BanName>(
      (context.options[0] as { allow?: BanName[] } | undefined)?.allow ?? [],
    )
    const { sourceCode } = context

    function check(node: StringNode, text: string): void {
      const source = sourceCode.getText(node)
      for (const [name, { pattern, reason }] of Object.entries(BANS)) {
        if (allow.has(name as BanName)) continue
        for (const m of text.matchAll(pattern)) {
          const cls = m[0].trimStart()
          // Source offset is never below the cooked one, so searching from it skips earlier
          // verbatim twins; an escaped class ahead of a plain twin still lands both on the plain copy.
          const found = source.indexOf(cls, m.index + m[0].length - cls.length)
          // An escaped class has no verbatim source, so flag the whole literal.
          const [from, to] =
            found < 0 ? node.range : [node.range[0] + found, node.range[0] + found + cls.length]
          context.report({
            message: `"${cls}" is banned (${name}): ${reason}`,
            loc: { start: sourceCode.getLocFromIndex(from), end: sourceCode.getLocFromIndex(to) },
          })
        }
      }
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
