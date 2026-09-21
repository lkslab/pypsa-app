/**
 * The report document's schema: StarterKit's prose (headings, lists,
 * blockquote, code, marks, hr, link), tables, images, and the five directive
 * nodes that carry the report's own grammar. `@tiptap/markdown` turns that
 * schema into the markdown round trip every node above configures itself for
 * (`markdownTokenName` / `parseMarkdown` / `renderMarkdown` /
 * `markdownTokenizer`). Heading levels are widened to the full 1-6 even
 * though the report scaffold (and the slash menu, later) only ever inserts
 * H2/H3: the markdown parser stores whatever level a heading token carries
 * regardless of `levels`, and `renderHTML` draws any level missing from that
 * list as `levels[0]` instead (an H5 with only [1, 2, 3, 4] configured drew
 * as an h1), so anything less than the full range would misrender content it
 * still parses and re-serializes correctly.
 *
 * Raw HTML stays off - nothing here adds an HTML node or a pass-through parse
 * rule. That does not mean unrecognized HTML survives as literal text: the
 * markdown parser runs source HTML through the browser's own HTML parser and
 * keeps only what the schema recognizes, so an unmatched element (e.g. a
 * bare `<div>` or `<script>`) is dropped - its tag disappears, and for an
 * element whose content the schema also has no home for (`<script>`'s text)
 * the content is dropped too, never executed and never rendered.
 *
 * `slashMenu` opts into the `/`-triggered block menu - the only extension
 * gated behind an option, since it is interactive machinery (a suggestion
 * popup that reaches into `useWorkspaceLayout`) with nothing to do in the
 * read-only markdown renderer `newReportEditor({editable: false})` also
 * serves. Its own popup component (`SlashMenu.tsx`) is a `.tsx` file, so the
 * `@tiptap/suggestion` wiring that renders it through `ReactRenderer` lives
 * here rather than there - `ReactRenderer` is a plain constructor call, not
 * JSX, so this stays a `.ts` module.
 */
import type { Extensions } from "@tiptap/core"
import { Extension } from "@tiptap/core"
import type { Transaction } from "@tiptap/pm/state"
import { Markdown } from "@tiptap/markdown"
import { Placeholder } from "@tiptap/extensions"
import { Image } from "@tiptap/extension-image"
import { TableKit } from "@tiptap/extension-table"
import { StarterKit } from "@tiptap/starter-kit"
import { ReactRenderer } from "@tiptap/react"
import Suggestion, { type SuggestionProps } from "@tiptap/suggestion"
import { SlashMenu, type SlashMenuProps } from "../SlashMenu"
import { SLASH_ITEMS, type SlashItem } from "../slash-items"
import { CalloutNode } from "./callout"
import { FigureDirective } from "./figure-node"
import { PlotDirective } from "./plot-node"
import { RowContainer } from "./row-node"
import { UnknownDirective } from "./unknown-directive"

export function reportExtensions(opts: { placeholder?: string; slashMenu?: boolean } = {}): Extensions {
  return [
    StarterKit.configure({
      heading: { levels: [1, 2, 3, 4, 5, 6] },
    }),
    TableKit,
    Image,
    CalloutNode,
    PlotDirective,
    FigureDirective,
    RowContainer,
    UnknownDirective,
    Markdown,
    Placeholder.configure({ placeholder: opts.placeholder }),
    ...(opts.slashMenu ? [SlashCommand] : []),
  ]
}

/** Only fires at an empty paragraph - the block holds nothing but the
 * trigger and whatever's been typed since. Resolves the block off
 * `transaction`, not `editor.state`: `shouldShow` runs from inside the
 * suggestion plugin's own `apply`, while that transaction is still being
 * folded into a new state - `editor.state` (`view.state`) at that point is
 * still the state from *before* this transaction, so reading it here saw a
 * block that hadn't been typed into yet and the gate only ever passed
 * because a chained `.focus()` had already dispatched (and settled) a prior,
 * separate transaction. */
function shouldShowAtEmptyBlock({ query, transaction }: { query: string; transaction: Transaction }): boolean {
  const { $from } = transaction.selection
  return $from.parent.type.name === "paragraph" && $from.parent.textContent === `/${query}`
}

/** The suggestion's `render()` lifecycle: mounts `SlashMenu` through
 * `ReactRenderer` and keeps it in step with the plugin's own state (items,
 * the highlighted row) and keyboard navigation. */
function renderSlashSuggestion() {
  let component: ReactRenderer<unknown, SlashMenuProps> | null = null
  let unmount: (() => void) | null = null
  let selectedIndex = 0
  let currentItems: SlashItem[] = []
  let select: (item: SlashItem) => void = () => {}

  const highlight = (index: number) => {
    if (currentItems.length === 0) return
    selectedIndex = ((index % currentItems.length) + currentItems.length) % currentItems.length
    component?.updateProps({ items: currentItems, selectedIndex, onHighlight: highlight, onSelect: select })
  }

  /** Keeps `selectedIndex` in range when the filtered list shrinks under it
   *  (typing narrows "Callout" and "List" down to just "Callout" while row 1,
   *  "List", was highlighted) - otherwise it points past the end of
   *  `currentItems` until the next arrow key happens to pull it back in.
   *  A momentarily empty list - the suggestion view's own intermediate
   *  "loading" `onUpdate`, dispatched with `items: []` before the real,
   *  filtered list resolves - leaves `selectedIndex` untouched rather than
   *  zeroing it: every keystroke would otherwise reset the highlight back to
   *  the top the instant the real items land. */
  const clampSelection = () => {
    if (currentItems.length === 0) return
    selectedIndex = Math.min(selectedIndex, currentItems.length - 1)
  }

  const teardown = () => {
    unmount?.()
    component?.destroy()
    component = null
    unmount = null
  }

  return {
    onStart: (props: SuggestionProps<SlashItem, SlashItem>) => {
      currentItems = props.items
      selectedIndex = 0
      select = (item) => props.command(item)
      component = new ReactRenderer(SlashMenu, {
        editor: props.editor,
        props: { items: currentItems, selectedIndex, onHighlight: highlight, onSelect: select },
      })
      // `mount` positions against `props.clientRect`, falling back to a zero
      // `DOMRect` itself when there's nothing to measure yet - no reason to
      // skip mounting here and leave the popup (and its keyboard handling)
      // absent for that first frame.
      unmount = props.mount(component.element)
    },
    onUpdate: (props: SuggestionProps<SlashItem, SlashItem>) => {
      currentItems = props.items
      clampSelection()
      select = (item) => props.command(item)
      component?.updateProps({ items: currentItems, selectedIndex, onHighlight: highlight, onSelect: select })
    },
    onKeyDown: ({ event }: { event: KeyboardEvent }) => {
      // Escape isn't handled here: the suggestion plugin's own `handleKeyDown`
      // already dispatches a metadata-only exit transaction on Escape
      // regardless of what this returns, which reaches `onExit` (= `teardown`)
      // through the normal started/stopped transition - a second teardown
      // here would just be redundant.
      if (event.key === "ArrowDown") {
        highlight(selectedIndex + 1)
        return true
      }
      if (event.key === "ArrowUp") {
        highlight(selectedIndex - 1)
        return true
      }
      if (event.key === "Enter") {
        const item = currentItems[selectedIndex]
        // Nothing to select (the momentarily empty intermediate list, or a
        // query matching zero items) - let Enter through rather than
        // swallowing a keystroke that does nothing here.
        if (!item) return false
        select(item)
        return true
      }
      return false
    },
    onExit: teardown,
  }
}

const SlashCommand = Extension.create({
  name: "slashCommand",

  addProseMirrorPlugins() {
    return [
      Suggestion<SlashItem, SlashItem>({
        editor: this.editor,
        char: "/",
        shouldShow: shouldShowAtEmptyBlock,
        items: ({ query }) =>
          SLASH_ITEMS.filter((item) => item.label.toLowerCase().includes(query.toLowerCase())),
        command: ({ editor, range, props }) => {
          editor.chain().focus().deleteRange(range).run()
          props.run(editor)
        },
        render: renderSlashSuggestion,
      }),
    ]
  },
})
