/**
 * The React view `entityRef` renders through, attached in
 * `doc/entity-ref-node.ts`, a thin wrapper over `ReferenceChip`, the same
 * chip the assistant's chat messages use for an inline reference. Always a
 * chip: the tokenizer in `entity-ref-node.ts` only ever produces a node with
 * a known kind and a non-empty id.
 */
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import type { RefKind } from "@/components/references/kinds"
import { ReferenceChip } from "@/components/references/ReferenceChip"

interface EntityRefAttrs {
  kind: RefKind
  id: string
}

export function EntityRefNodeView({ node, selected }: ReactNodeViewProps) {
  const { kind, id } = node.attrs as EntityRefAttrs

  return (
    <NodeViewWrapper as="span" className={selected ? "ring-1 ring-ring rounded-sm" : undefined}>
      <ReferenceChip kind={kind} id={id} />
    </NodeViewWrapper>
  )
}
