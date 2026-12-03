/**
 * The report schema, StarterKit prose, tables, images, and the six directive nodes, all
 * round-tripped through `@tiptap/markdown` via each node's `markdownTokenName` /
 * `parseMarkdown` / `renderMarkdown` / `markdownTokenizer`. `entityRef` is the odd one out,
 * an inline atom (`:run{id="…"}`) rather than a block leaf/container directive, see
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
 * element, never executed and never rendered. `OpaqueBlock` is the exception: raw HTML blocks and
 * comments are claimed by its tokenizer first and written back verbatim, shown as a chip.
 *
 * `slashMenu` and `atPicker` are the only extensions gated behind an option, since they're
 * interactive machinery with nothing to do in the read-only renderer
 * `newReportEditor({editable: false})` also serves. Their popups (`SlashMenu.tsx`,
 * `AtMenu.tsx`) are `.tsx` components, but the `@tiptap/suggestion` wiring that mounts them
 * through `ReactRenderer` is a plain constructor call, not JSX, so it lives here in this
 * `.ts` module instead. `renderSuggestion` is the one lifecycle factory both share, closed
 * over whichever popup component the caller passes it.
 */
import type { ComponentType } from "react"
import type { Extensions } from "@tiptap/core"
import { Extension } from "@tiptap/core"
import { PluginKey } from "@tiptap/pm/state"
import type { Transaction } from "@tiptap/pm/state"
import { Markdown } from "@tiptap/markdown"
import { Placeholder } from "@tiptap/extensions"
import { TableKit } from "@tiptap/extension-table"
import { StarterKit } from "@tiptap/starter-kit"
import { ReactRenderer } from "@tiptap/react"
import Suggestion, {
  type SuggestionFloatingUiOptions,
  type SuggestionProps,
} from "@tiptap/suggestion"
import { AtMenu } from "../AtMenu"
import type { AtItem, AtPickerOptions } from "../at-items"
import { SlashMenu } from "../SlashMenu"
import { SLASH_ITEMS, type SlashItem } from "../slash-items"
import { CalloutNode } from "./callout"
import { ReportCodeBlock } from "./code-block"
import { ENTITY_REF_NAME, EntityRefNode } from "./entity-ref-node"
import { ReportImage } from "./image-node"
import { ChartDirective } from "./chart-node"
import { CodeHighlight } from "./highlight"
import { OpaqueBlock } from "./opaque-block"
import { RowContainer } from "./row-node"

export function reportExtensions(
  opts: {
    placeholder?: string
    slashMenu?: boolean
    atPicker?: AtPickerOptions
    projectId?: string
    getReportName?: () => string | undefined
    getReportSlug?: () => string | undefined
  } = {},
): Extensions {
  return [
    StarterKit.configure({
      codeBlock: false,
      heading: { levels: [1, 2, 3, 4, 5, 6] },
    }),
    ReportCodeBlock,
    CodeHighlight,
    TableKit,
    ReportImage.configure({ projectId: opts.projectId }),
    CalloutNode,
    ChartDirective.configure({
      projectId: opts.projectId,
      getReportName: opts.getReportName,
      getReportSlug: opts.getReportSlug,
    }),
    RowContainer,
    OpaqueBlock,
    EntityRefNode,
    Markdown,
    Placeholder.configure({ placeholder: opts.placeholder }),
    ...(opts.slashMenu ? [SlashCommand.configure({ projectId: opts.projectId })] : []),
    ...(opts.atPicker ? [AtMention.configure({ getItems: opts.atPicker.getItems })] : []),
  ]
}

/** Only fires at an empty paragraph, the block holds nothing but the trigger and whatever's
 *  been typed since. Reads the block off `transaction`, not `editor.state`, because
 *  `shouldShow` runs from inside the suggestion plugin's own `apply` while that transaction
 *  is still being folded into a new state, so `editor.state` at that point is still the
 *  state from *before* this transaction. */
function shouldShowAtEmptyBlock({
  query,
  transaction,
}: {
  query: string
  transaction: Transaction
}): boolean {
  const { $from } = transaction.selection
  return $from.parent.type.name === "paragraph" && $from.parent.textContent === `/${query}`
}

export interface SuggestionMenuProps<T> {
  items: T[]
  selectedIndex: number
  onHighlight: (index: number) => void
  onSelect: (item: T) => void
}

/** The suggestion's `render()` lifecycle, mounts `Component` through `ReactRenderer` and
 * keeps it in step with the plugin's own state (items, the highlighted row) and keyboard
 * navigation. Shared by the slash and `@` menus, which differ only in which component this
 * closes over and which items/command their own `Suggestion` plugin feeds it. */
function renderSuggestion<T>(Component: ComponentType<SuggestionMenuProps<T>>) {
  return () => {
    let component: ReactRenderer<unknown, SuggestionMenuProps<T>> | null = null
    let unmount: (() => void) | null = null
    let selectedIndex = 0
    let currentItems: T[] = []
    let isLoading = false
    let select: (item: T) => void = () => {}

    const highlight = (index: number) => {
      if (currentItems.length === 0) return
      selectedIndex = ((index % currentItems.length) + currentItems.length) % currentItems.length
      component?.updateProps({
        items: currentItems,
        selectedIndex,
        onHighlight: highlight,
        onSelect: select,
      })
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
      onStart: (props: SuggestionProps<T, T>) => {
        currentItems = props.items
        isLoading = props.loading
        selectedIndex = 0
        select = (item) => props.command(item)
        component = new ReactRenderer(Component, {
          editor: props.editor,
          props: { items: currentItems, selectedIndex, onHighlight: highlight, onSelect: select },
        })
        // `mount` positions against `props.clientRect`, falling back to a zero
        // `DOMRect` itself when there's nothing to measure yet - no reason to
        // skip mounting here and leave the popup (and its keyboard handling)
        // absent for that first frame.
        unmount = props.mount(component.element)
      },
      onUpdate: (props: SuggestionProps<T, T>) => {
        isLoading = props.loading
        // The `@` picker's async `items()` reports a transitional
        // `{loading: true, items: []}` before each fetch settles; keep the last resolved
        // list on screen instead of flashing the popup empty. The slash menu's `items()`
        // is synchronous, so `loading` never turns true there and this is a no-op for it.
        if (!props.loading) {
          currentItems = props.items
          clampSelection()
        }
        select = (item) => props.command(item)
        component?.updateProps({
          items: currentItems,
          selectedIndex,
          onHighlight: highlight,
          onSelect: select,
        })
      },
      onKeyDown: ({ event }: { event: KeyboardEvent }) => {
        // Escape isn't handled here, the suggestion plugin's own `handleKeyDown` already
        // dispatches a metadata-only exit transaction on Escape regardless of what this
        // returns, reaching `onExit` (= `teardown`) through the normal started/stopped
        // transition, so a second teardown here would be redundant.
        // A fetch is in flight: only hold the keystroke back when there's a stale
        // (non-empty) list still on screen to navigate/commit. An empty list, e.g. the
        // first open before any fetch has resolved, has no popup visible (`AtMenu` renders
        // nothing for zero items) and nothing to hold onto, so these fall through instead.
        if (event.key === "ArrowDown") {
          if (isLoading && currentItems.length > 0) return true
          highlight(selectedIndex + 1)
          return true
        }
        if (event.key === "ArrowUp") {
          if (isLoading && currentItems.length > 0) return true
          highlight(selectedIndex - 1)
          return true
        }
        if (event.key === "Enter") {
          if (isLoading && currentItems.length > 0) return true
          const item = currentItems[selectedIndex]
          // Nothing to select (a query matching zero items) - let Enter through rather
          // than swallowing a keystroke that does nothing here.
          if (!item) return false
          select(item)
          return true
        }
        return false
      },
      onExit: teardown,
    }
  }
}

// Both suggestion plugins default to the same internal key (`suggestion$`) unless told
// otherwise, which ProseMirror rejects once slashMenu and atPicker are both active on one
// editor (`Adding different instances of a keyed plugin`), so each gets its own.
const SLASH_SUGGESTION_KEY = new PluginKey("slashCommand")
const AT_SUGGESTION_KEY = new PluginKey("atMention")

const SlashCommand = Extension.create<{ projectId?: string }>({
  name: "slashCommand",

  addOptions() {
    return { projectId: undefined }
  },

  addProseMirrorPlugins() {
    return [
      Suggestion<SlashItem, SlashItem>({
        pluginKey: SLASH_SUGGESTION_KEY,
        editor: this.editor,
        char: "/",
        shouldShow: shouldShowAtEmptyBlock,
        items: ({ query }) =>
          SLASH_ITEMS.filter((item) => item.label.toLowerCase().includes(query.toLowerCase())),
        command: ({ editor, range, props }) => {
          editor.chain().focus().deleteRange(range).run()
          props.run(editor, { projectId: this.options.projectId })
        },
        render: renderSuggestion(SlashMenu),
      }),
    ]
  },
})

// floating-ui's `Middleware` type, read off the suggestion option so `@floating-ui/dom`
// (only a transitive dependency) is never imported directly.
type FloatingUiMiddleware = NonNullable<SuggestionFloatingUiOptions["middleware"]>[number]

/** Clamps a popup's left edge so it stays 8px inside the viewport. */
export function clampX(x: number, floatingWidth: number, viewportWidth: number): number {
  const min = 8
  const max = Math.max(min, viewportWidth - floatingWidth - 8)
  return Math.min(Math.max(x, min), max)
}

/** Keeps the `@` popup on screen when `@` is typed mid-line on a narrow viewport: `flip`
 *  only picks the vertical side, and this runs after it. */
export const clampToViewport: FloatingUiMiddleware = {
  name: "clampToViewport",
  fn: ({ x, rects }) => ({
    x: clampX(x, rects.floating.width, document.documentElement.clientWidth),
  }),
}

/** The `@` reference picker, gated behind the `atPicker` option (see `reportExtensions`).
 *  Unlike the slash menu's empty-block gate, this uses `Suggestion`'s own default
 *  `shouldShow`, any text position, with `@` at the start of the block or after
 *  whitespace. */
const AtMention = Extension.create<AtPickerOptions>({
  name: "atMention",

  addOptions() {
    return { getItems: () => () => [] }
  },

  addProseMirrorPlugins() {
    return [
      Suggestion<AtItem, AtItem>({
        pluginKey: AT_SUGGESTION_KEY,
        editor: this.editor,
        char: "@",
        allowSpaces: false,
        items: ({ query }) => this.options.getItems()(query),
        floatingUi: { middleware: [clampToViewport] },
        command: ({ editor, range, props }) => {
          editor
            .chain()
            .focus()
            .deleteRange(range)
            .insertContent([
              { type: ENTITY_REF_NAME, attrs: { kind: props.kind, id: props.id } },
              { type: "text", text: " " },
            ])
            .run()
        },
        render: renderSuggestion(AtMenu),
      }),
    ]
  },
})
