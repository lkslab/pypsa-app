/**
 * The report document's schema: StarterKit's prose (headings capped to
 * H2/H3, lists, blockquote, code, marks, hr, link), tables, images, and the
 * five directive nodes that carry the report's own grammar. `@tiptap/markdown`
 * turns that schema into the markdown round trip every node above configures
 * itself for (`markdownTokenName` / `parseMarkdown` / `renderMarkdown` /
 * `markdownTokenizer`). Raw HTML stays off: nothing here adds an HTML node or
 * a pass-through parse rule, so unrecognized HTML in source markdown decays
 * to literal text instead of surviving as a node.
 */
import type { Extensions } from "@tiptap/core"
import { Markdown } from "@tiptap/markdown"
import { Placeholder } from "@tiptap/extensions"
import { Image } from "@tiptap/extension-image"
import { TableKit } from "@tiptap/extension-table"
import { StarterKit } from "@tiptap/starter-kit"
import { CalloutNode } from "./callout"
import { FigureDirective } from "./figure-node"
import { PlotDirective } from "./plot-node"
import { RowContainer } from "./row-node"
import { UnknownDirective } from "./unknown-directive"

export function reportExtensions(opts: { placeholder?: string } = {}): Extensions {
  return [
    StarterKit.configure({
      heading: { levels: [2, 3] },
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
  ]
}
