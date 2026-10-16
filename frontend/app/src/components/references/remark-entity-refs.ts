import type { Root, Text } from "mdast"
import type { Node } from "unist"
import { visit } from "unist-util-visit"
import { parseAttrs } from "@/lib/directive-attrs"
import { REF_KINDS } from "./kinds"

/**
 * An mdast node standing in for one `:run{…}` / `:network{…}` / `:report{…}` directive.
 * `hName`/`hProperties` are the escape hatch `mdast-util-to-hast` (via `remark-rehype`)
 * gives an otherwise-unhandled node type to become its own hast element, here
 * `<entity-ref kind refid>`, instead of falling back to a bare `<div>`. Registered in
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

/** A brace body: quoted strings (which may hold `}`) or any non-brace character. */
const BODY = String.raw`(?:"(?:\\.|[^"\\\n])*"|[^}"\n])*`
const REF_PATTERN = new RegExp(`:(${REF_KINDS.join("|")})\\{(${BODY})\\}`, "g")
const TRAILING_REF = new RegExp(String.raw`(?<!\w):[a-z]{0,7}(?:\{${BODY}(?:"(?:\\.|[^"\\\n])*)?)?$`)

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
 * Remark plugin turning `:run{id="…"}` / `:network{…}` / `:report{…}` directives into
 * `entityRef` nodes, which `response.tsx` maps to `ReferenceChip`. Directives in running
 * text always convert. A code span holding exactly one directive and nothing else converts
 * too, since the model sometimes backticks a ref it meant to cite; any other code span and
 * every fenced block stays literal, so code examples still show as code. A directive missing
 * `id` is left as text, since a chip needs it to resolve anything, and a kind other than the
 * three known ones never matches at all.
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
    visit(tree, "inlineCode", (node, index, parent) => {
      if (parent === undefined || index === undefined) return undefined
      const nodes = splitEntityRefs(node.value)
      if (nodes?.length !== 1 || nodes[0].type !== "entityRef") return undefined
      parent.children.splice(index, 1, nodes[0])
      return index + 1
    })
  }
}

/**
 * Strips a trailing partial directive, like `:run` or `:net{id="a`, so a half-written
 * reference never flashes as raw markdown while a turn is still streaming. Only meant for
 * the last text part mid-stream, once the turn settles the literal text should show as-is.
 */
export function hideTrailingRef(text: string): string {
  return text.replace(TRAILING_REF, "")
}
