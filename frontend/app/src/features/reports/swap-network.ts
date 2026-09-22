/**
 * Report-level "Swap network..." action. Every `::plot` directive node carries
 * one `network` attr. Repointing a study at a different network means
 * rewriting all of them at once, in the one ProseMirror transaction that
 * makes Ctrl+Z treat it as a single edit and the editor's own `onUpdate` arm
 * the existing autosave exactly like a keystroke would. Figure nodes carry no
 * `network` attr and are never touched.
 */
import type { Editor } from "@tiptap/core"
import { PLOT_NAME } from "./doc/plot-node"

/** The distinct networks referenced by `::plot` directives, in document order
 *  (first occurrence wins). Empty when the document holds no plot directive. */
export function plotNetworks(editor: Editor): string[] {
  const seen = new Set<string>()
  const ids: string[] = []
  editor.state.doc.descendants((node) => {
    if (node.type.name !== PLOT_NAME) return
    const network = node.attrs.network as string | null
    if (network && !seen.has(network)) {
      seen.add(network)
      ids.push(network)
    }
  })
  return ids
}

/**
 * Rewrites `network` from `from` to `to` on every `::plot` node currently set
 * to `from`, in one transaction. Returns how many nodes changed, dispatching
 * nothing (and leaving undo history untouched) when nothing matches.
 */
export function swapPlotNetwork(editor: Editor, from: string, to: string): number {
  const { state } = editor
  const tr = state.tr
  let count = 0
  state.doc.descendants((node, pos) => {
    if (node.type.name !== PLOT_NAME || node.attrs.network !== from) return
    tr.setNodeMarkup(pos, undefined, { ...node.attrs, network: to })
    count += 1
  })
  if (count > 0) editor.view.dispatch(tr)
  return count
}
