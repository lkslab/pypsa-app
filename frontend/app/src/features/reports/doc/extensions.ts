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
  ]
}
