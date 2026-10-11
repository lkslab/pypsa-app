/**
 * The ten blocks the slash menu can insert (and the one action it can run).
 * Each item transforms the current block in place (empty, by the menu's own
 * `shouldShow` gate), except `row`, which has no native command
 * and is built from an explicit replace, `chart` and `figure`, which defer their replace
 * to the `insertChart`/`insertFigure` dialogs' `insert` callbacks, and `assistant`, which
 * touches no editor content at all.
 */
import type { Editor } from "@tiptap/core"
import {
  BarChart3,
  Columns2,
  Heading2,
  Heading3,
  ImageIcon,
  List,
  MessageSquare,
  Minus,
  SquareCode,
  StickyNote,
  type LucideIcon,
} from "lucide-react"
import { requestNewChat } from "@/features/assistant"
import { showDialog } from "@/stores/dialogs"
import { useTabStore } from "@/stores/tabs"
import { CALLOUT_NAME } from "./doc/callout"
import { CHART_NAME } from "./doc/chart-node"
import { CELL_LANGUAGE } from "./doc/code-block"
import { FIGURE_NAME } from "./doc/figure-node"
import { ROW_NAME } from "./doc/row-node"

export interface SlashItem {
  id: string
  label: string
  icon: LucideIcon
  run: (editor: Editor) => void
}

/** Replaces the block the selection sits in with `content`, rather than
 *  inserting alongside it, `insertContent` at a cursor inside an empty
 *  paragraph would leave that paragraph behind as a stray empty sibling.
 *  Returns the replaced range's start, where `content` now sits, so a caller
 *  that needs to select the freshly inserted node doesn't have to re-resolve
 *  the same position itself. */
function replaceCurrentBlock(editor: Editor, content: Record<string, unknown>): number {
  const { $from } = editor.state.selection
  const from = $from.before()
  const to = $from.after()
  editor.chain().focus().insertContentAt({ from, to }, content).run()
  return from
}

export const SLASH_ITEMS: SlashItem[] = [
  {
    id: "heading",
    label: "Heading",
    icon: Heading2,
    run: (editor) => {
      editor.chain().focus().setNode("heading", { level: 2 }).run()
    },
  },
  {
    id: "subheading",
    label: "Subheading",
    icon: Heading3,
    run: (editor) => {
      editor.chain().focus().setNode("heading", { level: 3 }).run()
    },
  },
  {
    id: "list",
    label: "List",
    icon: List,
    run: (editor) => {
      editor.chain().focus().toggleBulletList().run()
    },
  },
  {
    id: "callout",
    label: "Callout",
    icon: StickyNote,
    run: (editor) => {
      editor.chain().focus().wrapIn(CALLOUT_NAME, { kind: "note" }).run()
    },
  },
  {
    id: "divider",
    label: "Divider",
    icon: Minus,
    run: (editor) => {
      editor.chain().focus().setHorizontalRule().run()
    },
  },
  {
    id: "row",
    label: "Row",
    icon: Columns2,
    run: (editor) => {
      replaceCurrentBlock(editor, {
        type: ROW_NAME,
        content: [{ type: "paragraph" }, { type: "paragraph" }],
      })
    },
  },
  {
    id: "chart",
    label: "Chart",
    icon: BarChart3,
    run: (editor) => {
      const projectId = useTabStore.getState().activeProjectId
      if (!projectId) return

      showDialog({
        kind: "insertChart",
        projectId,
        insert: (chartId) => {
          // Re-resolved at apply time, not captured in `run`: the dialog awaits a fetch and a
          // pick, and the doc can change under it (see the Figure item below).
          if (editor.isDestroyed) return
          const { $from } = editor.state.selection
          editor
            .chain()
            .focus()
            .insertContentAt({ from: $from.before(), to: $from.after() }, { type: CHART_NAME, attrs: { id: chartId } })
            .run()
        },
      })
    },
  },
  {
    id: "codeCell",
    label: "Code cell",
    icon: SquareCode,
    run: (editor) => {
      editor.chain().focus().setCodeBlock({ language: CELL_LANGUAGE }).run()
    },
  },
  {
    id: "figure",
    label: "Figure",
    icon: ImageIcon,
    run: (editor) => {
      const projectId = useTabStore.getState().activeProjectId
      if (!projectId) return

      showDialog({
        kind: "insertFigure",
        projectId,
        insert: (figureId) => {
          // Re-resolved fresh here, at apply time, rather than captured back
          // in `run` - the dialog awaits a fetch and a user pick, and the doc
          // can change under it in the meantime (`use-report-doc.ts`'s
          // save-conflict path calls `setContent` on this same live editor).
          // A numeric range captured earlier could then point past the new
          // doc's end or land inside unrelated content; re-reading
          // `editor.state` now instead is the same "current state, not a
          // stale snapshot" shape `swapPlotNetwork` (swap-network.ts) uses.
          if (editor.isDestroyed) return
          const { $from } = editor.state.selection
          const from = $from.before()
          const to = $from.after()
          editor
            .chain()
            .focus()
            .insertContentAt({ from, to }, { type: FIGURE_NAME, attrs: { id: figureId } })
            .run()
        },
      })
    },
  },
  {
    id: "assistant",
    label: "Ask the assistant",
    icon: MessageSquare,
    run: () => {
      const projectId = useTabStore.getState().activeProjectId
      if (projectId) requestNewChat(projectId)
    },
  },
]
