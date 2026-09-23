/**
 * The report schema, StarterKit prose, tables, images, and the six directive nodes, all
 * round-tripped through `@tiptap/markdown` via each node's `markdownTokenName` /
 * `parseMarkdown` / `renderMarkdown` / `markdownTokenizer`. `entityRef` is the odd one out,
 * an inline atom (`:run{id="…"}`) rather than a block leaf/container directive; see
 * `entity-ref-node.ts` for why it needs its own inline-level tokenizer. Heading levels are widened to
 * the full 1-6 even though only H2/H3 ever get inserted, because the markdown parser keeps
 * a heading's real level regardless of `levels`, and `renderHTML` draws any level missing
 * from that list as `levels[0]`, so a narrower range would misrender content it still
 * parses and re-serializes correctly.
 *
 * Raw HTML stays off, nothing here adds an HTML node or a pass-through parse rule. That does
 * not mean unrecognized HTML survives as literal text, the markdown parser runs source HTML
 * through the browser's own HTML parser and keeps only what the schema recognizes, dropping
 * both the tag and, where the schema has no home for it either, the content of an unmatched
 * element, never executed and never rendered. `HtmlComment` is the one exception: a study
 * report's `<!-- refs: ... -->`/`<!-- z:extra ... -->` marker lines need to survive a human
 * edit, so that one raw-HTML shape gets its own verbatim carrier, the same
 * `unknownDirective` pattern one level up in the directive grammar.
 *
 * `slashMenu` is the only extension gated behind an option, since it's interactive machinery
 * with nothing to do in the read-only renderer `newReportEditor({editable: false})` also
 * serves. Its popup (`SlashMenu.tsx`) is a `.tsx` component, but the `@tiptap/suggestion`
 * wiring that mounts it through `ReactRenderer` is a plain constructor call, not JSX, so it
 * lives here in this `.ts` module instead.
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
import { EntityRefNode } from "./entity-ref-node"
import { FigureDirective } from "./figure-node"
import { HtmlComment } from "./html-comment"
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
    HtmlComment,
    EntityRefNode,
    Markdown,
    Placeholder.configure({ placeholder: opts.placeholder }),
    ...(opts.slashMenu ? [SlashCommand] : []),
  ]
}

/** Only fires at an empty paragraph, the block holds nothing but the trigger and whatever's
 *  been typed since. Reads the block off `transaction`, not `editor.state`, because
 *  `shouldShow` runs from inside the suggestion plugin's own `apply` while that transaction
 *  is still being folded into a new state, so `editor.state` at that point is still the
 *  state from *before* this transaction. */
function shouldShowAtEmptyBlock({ query, transaction }: { query: string; transaction: Transaction }): boolean {
  const { $from } = transaction.selection
  return $from.parent.type.name === "paragraph" && $from.parent.textContent === `/${query}`
}

/** The suggestion's `render()` lifecycle, mounts `SlashMenu` through `ReactRenderer` and
 * keeps it in step with the plugin's own state (items, the highlighted row) and keyboard
 * navigation. */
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

  /** Keeps `selectedIndex` in range when the filtered list shrinks under it, otherwise it
   *  points past the end of `currentItems` until an arrow key pulls it back in. Leaves
   *  `selectedIndex` untouched on a momentarily empty list, the suggestion view's own
   *  intermediate update with `items: []` before the filtered list resolves, rather than
   *  zeroing it on every keystroke. */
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
      // Escape isn't handled here, the suggestion plugin's own `handleKeyDown` already
      // dispatches a metadata-only exit transaction on Escape regardless of what this
      // returns, reaching `onExit` (= `teardown`) through the normal started/stopped
      // transition, so a second teardown here would be redundant.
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
