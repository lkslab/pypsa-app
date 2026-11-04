/** The chip an `opaqueBlock` renders as: its raw source as text, never as HTML. */
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { cn } from "@/lib/utils"

export function OpaqueBlockView({ node, selected }: ReactNodeViewProps) {
  const raw = (node.attrs.raw ?? "") as string
  return (
    <NodeViewWrapper
      data-type="opaqueBlock"
      contentEditable={false}
      className={cn(
        // `!` because NodeViewWrapper inlines `white-space: normal`, which beats a plain class.
        "my-2 whitespace-pre-wrap! break-words rounded-md border bg-muted px-2 py-1 font-mono text-xs text-muted-foreground",
        selected && "ring-1 ring-ring",
      )}
    >
      {raw}
    </NodeViewWrapper>
  )
}
