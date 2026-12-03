// DESIGN.md §6 CTA copy bans.

import type { RuleTester } from "oxlint/plugins-dev"

type RuleModule = Parameters<InstanceType<typeof RuleTester>["run"]>[1]

interface AstNode {
  type: string
  parent?: AstNode | null
  range: [number, number]
  value?: unknown
  regex?: unknown
  name?: unknown
  computed?: boolean
  key?: AstNode
}

const LABEL_ATTRIBUTES = new Set(["label", "aria-label"])

/** A JSX attribute `label` or `aria-label` holding the literal, bare or inside `{"…"}`. */
function isLabelAttribute(node: AstNode): boolean {
  const owner = node.parent?.type === "JSXExpressionContainer" ? node.parent.parent : node.parent
  if (owner?.type !== "JSXAttribute") return false
  const name = (owner as { name?: AstNode }).name
  return name?.type === "JSXIdentifier" && LABEL_ATTRIBUTES.has(name.name as string)
}

/** The value of an object property keyed `label`. */
function isLabelProperty(node: AstNode): boolean {
  const prop = node.parent
  if (prop?.type !== "Property" || prop.computed) return false
  const { key } = prop as { key?: AstNode }
  if ((prop as { value?: AstNode }).value !== node || !key) return false
  return (
    (key.type === "Identifier" && key.name === "label") ||
    (key.type === "Literal" && key.value === "label")
  )
}

export const ctaCopy: RuleModule = {
  meta: {
    type: "problem",
    schema: [
      {
        type: "object",
        properties: {
          allow: { type: "array", items: { type: "string" }, uniqueItems: true },
        },
        additionalProperties: false,
      },
    ],
  },
  create(context) {
    const allow = new Set<string>(
      (context.options[0] as { allow?: string[] } | undefined)?.allow ?? [],
    )

    function report(node: AstNode, text: string): void {
      context.report({
        node,
        message: `"${text}" is CTA copy: DESIGN.md §6 wants verb + noun, never "New X" or bare "OK"`,
      })
    }

    function isBanned(text: string): boolean {
      return text.startsWith("New ") || text.trim() === "OK"
    }

    return {
      JSXText(node: AstNode) {
        const text = (node.value as string).trim()
        if (isBanned(text) && !allow.has(text)) report(node, text)
      },
      Literal(node: AstNode) {
        const text = node.value
        if (node.regex || typeof text !== "string" || allow.has(text) || !isBanned(text)) return
        // OK is flagged anywhere, New X only in label positions.
        if (text.trim() === "OK" || isLabelAttribute(node) || isLabelProperty(node)) {
          report(node, text.trim())
        }
      },
    }
  },
}
