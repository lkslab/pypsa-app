/** A `{python}` code block drawn as a code cell, with a tag, a state dot, a margin ordinal and an
 *  output slot, plus a floating pill (`CHART_PILL_ROOT_CLASSES`, the same chrome `ChartPill` uses)
 *  offering "Run to here" and Delete while selected in an editable document. */
import {
  NodeViewContent,
  NodeViewWrapper,
  useEditorState,
  type ReactNodeViewProps,
} from "@tiptap/react"
import { Play, Trash2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { CHART_PILL_ROOT_CLASSES } from "@/features/charts"
import { cn } from "@/lib/utils"
import { useCellRun, type CellState } from "./cell-bindings"
import { ExecGate } from "./ExecGate"
import { isCellLanguage } from "./doc/code-block"

const DOT_CLASSES: Record<CellState, string> = {
  none: "bg-muted-foreground/40",
  queued: "bg-muted-foreground",
  running: "bg-info animate-pulse",
  done: "bg-success",
  stale: "bg-warning",
  error: "bg-destructive",
}

/** The output block's left hairline: a plain border by default, dashed and
 *  dimmed for a stale carry-over, destructive for a failed cell, info-colored
 *  and dimmed while a later run passes over it (the old output stays put). */
const HAIRLINE_CLASSES: Record<CellState, string> = {
  none: "border-border",
  queued: "border-border",
  running: "border-info opacity-60",
  done: "border-border",
  stale: "border-border border-dashed opacity-60",
  error: "border-destructive",
}

/** UTF-16 string to base64, for a mime value the driver ships as plain text
 *  (svg) rather than already-base64-encoded bytes (png). */
function textToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text)
  let binary = ""
  bytes.forEach((byte) => {
    binary += String.fromCharCode(byte)
  })
  return btoa(binary)
}

/** A sandboxed frame renders with no access to the app's own theme, so left
 *  alone it draws the UA's light-mode default (white background, black
 *  text) even in dark mode. `color-scheme: light dark` lets the browser pick
 *  its own default canvas/text colors for whichever mode is active, and the
 *  explicit `Canvas`/`CanvasText` system-color declarations plus a small
 *  default font keep an unstyled snippet's background and body text readable
 *  either way -- as far as a sandbox with no access to the parent page's CSS
 *  can respect the app's own theme. */
function wrapHtmlOutput(html: string): string {
  return `<style>:root{color-scheme:light dark}body{margin:0;padding:0.5rem;background:Canvas;color:CanvasText;font:13px/1.4 ui-sans-serif,system-ui,sans-serif}</style>${html}`
}

/** One `execute_result`/`display_data` mime bundle, first mime present wins. */
function renderMimeBundle(data: unknown, key: number) {
  if (typeof data !== "object" || data === null) return null
  const bundle = data as Record<string, unknown>

  const png = bundle["image/png"]
  if (typeof png === "string") {
    return (
      <img
        key={key}
        alt="Cell output"
        className="max-w-full"
        src={`data:image/png;base64,${png}`}
      />
    )
  }
  const svg = bundle["image/svg+xml"]
  if (typeof svg === "string") {
    return (
      <img
        key={key}
        alt="Cell output"
        className="max-w-full"
        src={`data:image/svg+xml;base64,${textToBase64(svg)}`}
      />
    )
  }
  const html = bundle["text/html"]
  if (typeof html === "string") {
    return (
      <iframe
        key={key}
        sandbox=""
        srcDoc={wrapHtmlOutput(html)}
        title="Cell output"
        className="h-64 w-full overflow-auto border-0"
      />
    )
  }
  const plain = bundle["text/plain"]
  if (typeof plain === "string") {
    return (
      <pre key={key} className="text-xs whitespace-pre-wrap">
        {plain}
      </pre>
    )
  }
  return null
}

/** One Jupyter output object, dispatched on `output_type`. */
function renderOutput(output: Record<string, unknown>, key: number) {
  switch (output.output_type) {
    case "stream": {
      const text = Array.isArray(output.text)
        ? (output.text as unknown[]).join("")
        : String(output.text ?? "")
      return (
        <pre key={key} className="text-xs whitespace-pre-wrap">
          {text}
        </pre>
      )
    }
    case "error": {
      const traceback = Array.isArray(output.traceback)
        ? (output.traceback as unknown[]).join("")
        : ""
      return (
        <pre key={key} className="text-xs whitespace-pre-wrap text-destructive">
          {traceback}
        </pre>
      )
    }
    case "execute_result":
    case "display_data":
      return renderMimeBundle(output.data, key)
    default:
      return null
  }
}

export function CodeCellNodeView({ editor, getPos, selected, deleteNode }: ReactNodeViewProps) {
  const { bindings, start, isRunning, isStarting } = useCellRun()
  // Counts only top-level fences (direct children of `doc`), the same rule
  // `collectCellCodes` and the node-view factory (`doc/code-block.ts`) apply,
  // so this ordinal, the provider's bindings array and the backend's
  // `extract_cells` all number cells identically.
  const ordinal = useEditorState({
    editor,
    selector: ({ editor: current }) => {
      const at = getPos()
      if (at === undefined) return null
      let count = 0
      current.state.doc.forEach((node, pos) => {
        if (pos > at) return
        if (node.type.name === "codeBlock" && isCellLanguage(node.attrs.language as string | null))
          count += 1
      })
      return count
    },
  })

  const binding = ordinal !== null ? bindings[ordinal - 1] : undefined
  const state: CellState = binding?.state ?? "none"
  const outputs = binding?.outputs ?? []

  return (
    <NodeViewWrapper data-type="codeCell" data-cell-state={state} className="relative">
      {selected && editor.isEditable && (
        <div className={CHART_PILL_ROOT_CLASSES} contentEditable={false}>
          <ExecGate>
            {(off) => (
              <Button
                variant="ghost"
                size="xs"
                shape="pill"
                disabled={off || isRunning || isStarting || ordinal === null}
                onClick={() => {
                  if (ordinal !== null) start(ordinal - 1)
                }}
              >
                <Play className="size-3.5" />
                Run to here
              </Button>
            )}
          </ExecGate>
          <IconButton
            label="Delete"
            variant="ghost"
            size="icon-sm"
            shape="pill"
            onClick={deleteNode}
          >
            <Trash2 className="size-4" />
          </IconButton>
        </div>
      )}
      <span
        contentEditable={false}
        className="absolute top-3.5 -left-8 hidden text-xs leading-5 text-muted-foreground tabular-nums select-none @min-[900px]:inline"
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
          <span
            role="img"
            aria-label={`cell state: ${state}`}
            title={`cell state: ${state}`}
            className={cn("size-1.5 rounded-full", DOT_CLASSES[state])}
          />
          {state === "stale" && "stale"}
        </span>
      </pre>
      <div data-slot="cell-output" contentEditable={false}>
        {outputs.length > 0 && (
          <div className={cn("mt-2 space-y-2 border-l-2 pl-3", HAIRLINE_CLASSES[state])}>
            {outputs.map((output, i) => renderOutput(output, i))}
          </div>
        )}
      </div>
    </NodeViewWrapper>
  )
}
