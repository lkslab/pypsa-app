/**
 * The React view `entityRef` renders through, attached in
 * `doc/entity-ref-node.ts`, a thin wrapper over `ReferenceChip`, the same
 * chip the assistant's chat messages use for an inline reference. The
 * fallback to literal directive text is defensive only, the tokenizer in
 * `entity-ref-node.ts` never produces a node `ReferenceChip` can't resolve.
 */
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { isRefKind } from "@/components/references/kinds"
import { ReferenceChip } from "@/components/references/ReferenceChip"

interface EntityRefAttrs {
  kind: string | null
  id: string | null
}

export function EntityRefNodeView({ node, selected }: ReactNodeViewProps) {
  const attrs = node.attrs as EntityRefAttrs
  const kind = attrs.kind ?? ""
  const id = attrs.id ?? ""

  return (
    <NodeViewWrapper as="span" className={selected ? "ring-1 ring-ring rounded-sm" : undefined}>
      {isRefKind(kind) && id ? (
        <ReferenceChip kind={kind} id={id} />
      ) : (
        <span className="text-muted-foreground">{`:${kind}{id="${id}"}`}</span>
      )}
    </NodeViewWrapper>
  )
}
