import type { Root, Text } from "mdast"
import type { Node } from "unist"
import { visit } from "unist-util-visit"
import { parseAttrs } from "@/lib/directive-attrs"

/**
 * An mdast node standing in for one `:run{…}` / `:network{…}` / `:report{…}` directive.
 * `hName`/`hProperties` are the escape hatch `mdast-util-to-hast` (via `remark-rehype`)
 * gives an otherwise-unhandled node type to become its own hast element - here
 * `<entity-ref kind refid>` - instead of falling back to a bare `<div>`. Registered in
 * `PhrasingContentMap` so it type-checks as running text alongside `Text`, `Link`, etc.
 */
export interface EntityRefNode extends Node {
  type: "entityRef"
  data: {
    hName: "entity-ref"
    hProperties: { kind: string; refid: string }
  }
}

declare module "mdast" {
  interface PhrasingContentMap {
    entityRef: EntityRefNode
  }
}

const REF_PATTERN = /:(run|network|report)\{([^}\n]*)\}/g

/** Split one text node's value on directives that carry a non-empty `id`. `null` when the
 * text has nothing to split, so the caller can leave the original node in place. */
function splitEntityRefs(value: string): (Text | EntityRefNode)[] | null {
  const nodes: (Text | EntityRefNode)[] = []
  let cursor = 0
  for (const match of value.matchAll(REF_PATTERN)) {
    const [directive, kind, body] = match
    const id = parseAttrs(body).id
    if (!id) continue
    const start = match.index
    if (start > cursor) nodes.push({ type: "text", value: value.slice(cursor, start) })
    nodes.push({ type: "entityRef", data: { hName: "entity-ref", hProperties: { kind, refid: id } } })
    cursor = start + directive.length
  }
  if (nodes.length === 0) return null
  if (cursor < value.length) nodes.push({ type: "text", value: value.slice(cursor) })
  return nodes
}

/**
 * Remark plugin turning `:run{id="…"}` / `:network{…}` / `:report{…}` directives inside
 * running text into `entityRef` nodes, which `response.tsx` maps to `ReferenceChip`. Only
 * `text` nodes are visited, so a directive written inside a code span or fenced block
 * stays literal. A directive missing `id` is left as text - the id is what a chip needs to
 * resolve anything - and a kind other than the three known ones never matches at all.
 */
export function remarkEntityRefs() {
  return (tree: Root) => {
    visit(tree, "text", (node, index, parent) => {
      if (parent === undefined || index === undefined) return undefined
      const nodes = splitEntityRefs(node.value)
      if (nodes === null) return undefined
      parent.children.splice(index, 1, ...nodes)
      return index + nodes.length
    })
  }
}

/**
 * Strips a trailing fragment of assistant text that could still turn into a reference once
 * more tokens stream in - `:run`, `:net{id="a` - so a half-written directive never flashes as
 * raw markdown mid-stream. Meant for the last text part of a turn while it is still
 * streaming; once the turn settles the literal text (including a directive that never
 * resolved, e.g. an unknown kind or a missing `id`) should show as-is.
 */
export function hideTrailingRef(text: string): string {
  return text.replace(/(?<=^|\s):[a-z]{0,7}(?:\{[^}\n]*)?$/, "")
}
