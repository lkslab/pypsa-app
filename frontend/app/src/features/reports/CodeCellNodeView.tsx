/**
 * A `{python}` code block drawn as a code cell: the stock block with a `python` tag and
 * a state dot top-right, its ordinal in the left margin, and an output slot below.
 * Nothing runs yet, so the state is always `none` and the slot stays empty.
 */
import { NodeViewContent, NodeViewWrapper, useEditorState, type ReactNodeViewProps } from "@tiptap/react"
import { cn } from "@/lib/utils"
import { isCellLanguage } from "./doc/code-block"

export type CellState = "none" | "queued" | "running" | "done" | "stale" | "error"

const DOT_CLASSES: Record<CellState, string> = {
  none: "bg-muted-foreground/40",
  queued: "bg-muted-foreground",
  running: "bg-info animate-pulse",
  done: "bg-success",
  stale: "bg-warning",
  error: "bg-destructive",
}

/** Nothing runs cells yet. */
function cellState(): CellState {
  return "none"
}

export function CodeCellNodeView({ editor, getPos }: ReactNodeViewProps) {
  const state = cellState()
  const ordinal = useEditorState({
    editor,
    selector: ({ editor: current }) => {
      const at = getPos()
      if (at === undefined) return null
      let count = 0
      current.state.doc.descendants((node, pos) => {
        if (pos > at) return false
        if (node.type.name === "codeBlock" && isCellLanguage(node.attrs.language as string | null)) count += 1
        return true
      })
      return count
    },
  })

  return (
    <NodeViewWrapper data-type="codeCell" data-cell-state={state} className="relative">
      <span
        contentEditable={false}
        className="absolute top-3 -left-8 hidden text-xs text-muted-foreground tabular-nums select-none @min-[900px]:inline"
      >
        {ordinal}
      </span>
      <pre className="relative">
        <NodeViewContent<"code"> as="code" />
        <span
          contentEditable={false}
          className="absolute top-2 right-3 flex items-center gap-1.5 text-xs text-muted-foreground select-none"
        >
          python
          <span aria-hidden className={cn("size-1.5 rounded-full", DOT_CLASSES[state])} />
          {state === "stale" && "stale"}
        </span>
      </pre>
      <div data-slot="cell-output" contentEditable={false} />
    </NodeViewWrapper>
  )
}
