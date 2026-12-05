# frontend/DESIGN.md

Rules for anyone touching `frontend/`. Paths are relative to `frontend/app/`. Each rule cites the file that
defines or exemplifies it.

## 1. Tokens

- Fonts: `--font-sans` system stack, `--font-mono` JetBrains Mono Variable (`src/index.css` `@theme inline`,
  import on line 1). No other font.
- Type scale, app chrome: 11 (`text-2xs`, panel caption), 12 (`text-xs`, caption), 13 (`text-panel`, panel body),
  14 (`text-sm`, body), 24 (`text-2xl`, page title). 11 and 13 are named `--text-*` tokens in `src/index.css`,
  never `text-[13px]` (`src/components/list-rows.tsx`). No `text-base`, `text-lg`, `text-xl` in chrome.
- Type scale, report document only: 32px title, 20px H2, 16px H3, 15px body at 1.6 line-height,
  set directly in CSS rather than the Tailwind scale above (`.report-title`,
  `.report-doc .ProseMirror h2`/`h3`/`p` in `src/index.css`).
- Weights: `font-semibold` page titles, `font-medium` emphasis and headers, regular body. Hierarchy descends
  in weight and tone, never in size alone. `font-mono text-xs` for paths, ids, logs (`features/runs/detail/LogPanel.tsx`).
- Spacing: Tailwind 4px grid only. No arbitrary `[Npx]` sizes; `h-[22px]` is `h-6`, `[35px]` is `h-9`.
  Page container `px-6 py-10 gap-8` (`features/projects/ProjectsListPage.tsx`), sections `gap-8`, inside a
  block `gap-2` to `gap-4`, toolbars `px-3 py-1.5` (`workspace/Toolbar.tsx`).
- Radius tokens: sm 6, md 8, lg 10, xl 14, 2xl 24 (`--radius`, `--radius-*` in `src/index.css`).
  Nesting rule: outer = inner + padding. Sanctioned pairs: `p-1` + `rounded-sm` in `rounded-lg`,
  `p-2` + `rounded-sm` in `rounded-xl`, `p-4` + `rounded-md` in `rounded-2xl` (cards). Stock `ui/` internals
  are accepted as shipped.
- Shadows: `--shadow-xs` to `--shadow-2xl` in `src/index.css`, no `2xs`. Only floating layers (popover,
  dropdown, dialog) cast shadows, all of them `--shadow-overlay` over `--scrim` (see §3 Overlays). Cards use
  `ring-1 ring-foreground/10` (`ui/card.tsx`).
- Tab strip rules are inset, casting nothing: `shadow-tab-active` (primary top rule) and `shadow-tab-unseen` (warning top rule plus inset glow, outranks the active rule; the flagged tab keeps its normal text colour) in `src/index.css`.
- Z-index: one named scale outside `ui/`, utilities in `src/index.css`, merged by `cn()` (`z` group in `src/lib/utils.ts`).

  | Name | Value | Meaning |
  |---|---|---|
  | none | DOM order | paints above unlifted siblings only, no z utility |
  | `z-raised` | 10 | lifted within its component: pinned body cells, controls above a stretched link, the map widget frame, timeline sticky headers |
  | `z-sticky` | 20 | sticky headers, the map control stack |
  | `z-pinned` | 30 | a pinned cell that must beat a sticky header (the table corner) |
  | `z-overlay` | 40 | a cover over a pane or region: split-drop highlight, tab-strip drop indicator, report table of contents |
  | `z-50` | 50 | portalled `ui/` surfaces, the ceiling, `ui/` only, never named |

  Level 0 is DOM order: an element that only needs to paint above unlifted siblings gets no z utility
  (the loading spinner overlay in `features/networks/map/MapView.tsx`). Portalled `ui/` surfaces sit at
  `z-50`, the ceiling: it has no name and nothing outside `ui/` reaches it; stock `ui/` internals at z-10
  and z-20 are accepted as shipped. A component using more than one named level puts `isolate` on its
  root, and the pane wrapper is isolated, so a level only competes with its siblings
  (`features/networks/tables/TablesView.tsx`, `workspace/EditorGroup.tsx`).
- Palette, semantic tokens only, no primitive layer (`src/index.css` `:root` and `.dark`):
  `background`, `canvas`, `surface-low`, `card`, `popover`, `muted`, `accent`, `secondary`, `border`,
  `input`, `ring`; `primary` (brand green, the one saturated UI color); status `success`, `info`, `warning`,
  `destructive`; `chart-1..5`; chrome `sidebar-*`, `chrome`, `chrome-border`, `editor`, `tab-active`,
  `list-item-hover`.
- Run status maps onto Badge variants: QUEUED `secondary`, RUNNING `info`, COMPLETED `success`, FAILED
  and CRASHED `destructive`, CANCELLED `muted` (`components/run-status.tsx`). No raw palette classes
  (`amber-*`, `sky-*`, `red-*`, `white`) anywhere, light or `dark:`.
- Dark mode: `.dark` class (`@custom-variant dark`, `src/lib/theme.ts`). Every surface is a lighter
  tone of the dark ground, never a light card. Saturated hues only through the lower-chroma dark tokens.
- Icons: lucide only (`components.json`), colored by `currentColor` or `text-muted-foreground`. Colored
  icons only for status through the status tokens, except the study-topic tile glyphs (`features/assistant/topic-icons.tsx`, two-tone: `currentColor` plus one `chart-N` accent). `size-4` in buttons, `size-3.5` in cells, `size-3` in
  xs controls.

## 2. Layout and hierarchy

- Shell: `DevBanner` > `SidebarProvider` > `Sidebar` + `SidebarInset bg-editor`. On `md` and up a
  project workspace has no header row: the tab strip is the top row and its trailing slot carries the
  chat toggle (`workspace/TabStrip.tsx`). Outside workspaces and on mobile a header row (`h-11 border-b
  border-chrome-border`) carries the breadcrumbs (`shell/AppShell.tsx`). Pages render in `Outlet` and own
  their scroll (`h-full overflow-y-auto`). `body` never scrolls.
- List page: `div.h-full.overflow-y-auto` > `div.mx-auto.flex.max-w-5xl.flex-col.gap-8.px-6.py-10`.
  Header row `flex flex-wrap items-end gap-4`: `h1.text-2xl.font-semibold.tracking-tight` + one-line
  `p.text-sm.text-muted-foreground` left, actions right (`ProjectsListPage.tsx`). Admin `max-w-6xl`.
- Tab pane: `flex h-full flex-col` > `SectionBar` (`workspace/SectionBar.tsx`, `h-8`, `text-panel`, hairline
  below, scrolls sideways with a trailing fade, rendered only when a kind has more than one section) >
  the active section's `Toolbar` (`workspace/Toolbar.tsx`, left and right clusters, `px-3 py-1.5`) > body,
  assembled by `workspace/TabPage.tsx` from the kind's descriptor. A section has its own toolbar, body and
  the `section` URL field; anything that switches rendering inside a section is a toolbar control
  (`features/runs/detail/ConfigTab.tsx`), never a second bar; one item's detail is a sheet addressed in
  the URL (`features/runs/detail/JobSheet.tsx`); the tab strip names the entity, so no pane repeats it.
- Settings is a dialog, not a page: a section list
  in a 14rem column (`grid-cols-settings`) beside a scrolling pane (`features/settings/SettingsDialog.tsx`,
  panes in `panes.tsx`).
- Containers: white space groups, surfaces emphasize. One `Card` per view at most, and only around a table
  or a floating panel. No card inside a card, no bordered section wrappers.
- Metadata: one `·`-separated `text-xs text-muted-foreground` line (`features/runs/detail/RunMetaLine.tsx`).
- Metric blocks (reports, run overview): label `text-xs text-muted-foreground`, hero number
  `text-2xl font-semibold tabular-nums`, one context or delta line, one metadata line, left-aligned. No
  sparkline without an axis.
- Key/value: `dl.grid.grid-cols-[auto_1fr].gap-x-6.gap-y-1.5.text-sm`, `dt.text-muted-foreground`
  (`features/settings/panes.tsx`).
- Actions per view: one `default` Button, `outline` secondaries, `ghost` tertiaries, at most three visible
  in a header or an alert, the rest in a `DropdownMenu` overflow (`ProjectsListPage.tsx`).
- Progressive disclosure over density: advanced options behind `Collapsible`, details behind the
  row menu, never all at once.
- Text alignment: left. Centered only for single-line titles in `Empty` and auth cards.
- Responsive: only `md` and `lg` breakpoints (`hidden md:table-cell`, `hidden lg:table-cell` in
  `ProjectsListPage.tsx`). Every page is usable at 768px.

## 3. Components

- shadcn only, style `base-nova` on Base UI, neutral, lucide (`components.json`), from `src/components/ui/`.
  In use: alert, alert-dialog, avatar, badge, breadcrumb, button, card, checkbox, collapsible, combobox,
  command, context-menu, dialog, dropdown-menu, dropzone, empty, field, file-upload, input, input-group,
  item, kbd, label, pagination, popover, progress, resizable, scroll-area, select, separator, sheet,
  sidebar, skeleton, sonner, spinner, switch, table, tabs, textarea, toggle, toggle-group, tooltip.
- Shared widgets: `components/list-controls.tsx` (SearchInput, FacetFilter, ColumnsMenu, SortButton,
  ListTable, Pager), `list-rows.tsx` (Row, Empty, ErrorState, InfoRow, TitleAction), `skeletons.tsx`,
  `date-time.tsx`, `ConfirmDialog.tsx`, `workspace/SectionBar.tsx`, `workspace/Toolbar.tsx`,
  `workspace/TabPage.tsx`.
- No new primitives in `ui/`, no hand-written ones. Add via the shadcn registry. Never edit `ui/` files
  beyond authoring variants (`*-variants.ts` plus the prop pass-through in the component); override
  structural primitives with `className` or `[data-slot]` rules in `src/index.css` (input-fill block at its end).
- Button, IconButton, Badge, Tabs and Toggle take their look from variants only: `no-restyle` denies
  color, typography, shape, effects and motion classes on them, leaving spacing and layout.
- Button variants beyond shadcn's: `muted` (ghost with muted text), `inverse` (hover for icons on a
  `primary` fill), `danger` (solid red, the action of a destructive confirm only; row actions keep the
  tinted `destructive`), `shape="pill"` (`rounded-full` at any size). `outline` pins `text-foreground`, so it
  never inherits a parent's color. Compact text is `size="xs"`, not `text-xs` (`ui/button-variants.ts`).
- Toggle takes the same `shape="pill"` (`ui/toggle-variants.ts`). A form choice of two or three short
  options is a `ToggleGroup variant="segmented"` at its natural width, never stretched
  (`features/admin/dialogs.tsx`); more options take a Select.
- Badge: `size` `sm` (counts, `tabular-nums`), `default`, `lg` (chips); status tones `info`, `success`,
  `warning`, `muted` (`ui/badge-variants.ts`).
- Button states: default, hover, `active:translate-y-px`, loading (`Spinner` or `Loader2 animate-spin`
  inside, button disabled), disabled, `aria-disabled` (dimmed but still hoverable, for a tooltip
  explaining why), focus ring in `primary`, offset 2px on the `default` variant (`ui/button-variants.ts`). Dialog footer buttons `min-w-24`.
- Reveal-on-hover lives on a row-owned wrapper around the button (`opacity-0 group-hover:opacity-100`),
  never on the button (`workspace/TabStrip.tsx`).
- Tooltips on every icon-only button. A button bound in `src/lib/keys.ts` shows its shortcut with `Kbd`
  in the tooltip (`shell/CommandPalette.tsx`).
- Loading: `PageSkeleton`, `TableSkeleton`, `DetailSkeleton` match the shape they replace
  (`components/skeletons.tsx`). `Spinner` renders after a 150 ms delay (`ui/spinner.tsx` `delay` prop).
- Empty: `Empty` + `EmptyHeader` + `EmptyTitle` + one `EmptyDescription` sentence of at most
  40 characters (one line at 375px at `text-sm`) + at most one CTA in `EmptyContent`, present only when an
  action from here ends the empty state; `border-0 py-0` inside a table (`ProjectsListPage.tsx`,
  `components/NotFound.tsx`); inside a tab or board, `border-0` and top-aligned in the section's flow
  (`flex-none`, never centred in the tab height), see `features/runs/detail/OutputsTab.tsx`.
- Error: read hooks throw and `QueryBoundary.tsx` catches, so a failed read never renders as an empty
  state. The ladder: a 404 renders `NotFound` (or the caller's `notFound`) and reports through
  `onNotFound`; any other API error renders its message with a retry that refetches the failed
  queries; a render crash falls to `ErrorBoundary.tsx`, a generic sentence plus collapsible details,
  never the raw exception as the headline. Boundaries nest and the nearest wins. Decorative reads
  (a tab's name, a status chip) opt out with `throwOnError: false` and fall back quietly; surfaces
  with partial failure (the map, a chart, the config tab) opt out too and render their own inline error.
- Dialogs: requested via `showDialog({ kind })` (`src/stores/dialogs.ts`), hosted once in
  `shell/AppDialogs.tsx`. Confirms go through `ConfirmDialog.tsx`.
- Overlays: dialogs, sheets, popovers and menus share one surface, 12px radius, `--shadow-overlay` and
  the `--scrim` backdrop, set by the `[data-slot]` block in `src/index.css`. Dialogs have 24px padding and
  no footer band. Width comes from `DialogContent size`: `sm` 384 (default, short forms and confirms),
  `md` 480, `lg` 640, `xl` 896 (fixed 80vh height), `full` 85vw (viewers), never a `max-w-*` class. A body that can outgrow the viewport
  goes in `DialogBody` (`components/DialogBody.tsx`), which scrolls and shows hairlines only on overflow.
  Tabs in a dialog sit under the header with one footer below them (`features/projects/dialogs.tsx`).
  Sheets float inset from the edge, header ruled off, actions pinned at the bottom
  (`features/runs/detail/JobSheet.tsx`).
- Dialog footer: Cancel, then the verb + noun primary, right-aligned; stacked primary-on-top on phones.
  Escape hatches and status ("GitHub issue instead", "3 selected") sit left via `md:mr-auto`.

## 4. Tables

- List pages: shadcn `Table` inside one `Card gap-0 py-0` via `ListTable` (`list-controls.tsx`). Cells
  `px-4 py-3`. Primary column sticky left. Header labels short, abstract ones get a `Tooltip`.
- Rows: click target via `role="button"`, `tabIndex`, Enter/Space handler (`list-controls.tsx`). Last
  column is one `size-7` ghost icon `DropdownMenu` with `aria-label`; never multiple inline action buttons.
- Panel rows: 24px lists built on `Row` (`list-rows.tsx`) get their row menu from `Row`'s `menu` prop,
  which renders the `icon-xs` trigger. `reveal` puts it on the row-owned hover wrapper. A list renders
  no trigger of its own.
- Toolbar right-aligned: `SearchInput w-56 h-8`, `FacetFilter`, ghost sm `Reset` when filtered,
  `ColumnsMenu`. Footer: `text-sm text-muted-foreground` count + `Pager` (`ProjectsListPage.tsx`).
- States: `TableSkeleton` while loading, `empty` and `filteredEmpty` with a
  clear-filters button (`ProjectsListPage.tsx`).
- Data grids (`components/list-controls.tsx` ListTable, `features/networks/tables/`): dense `p-2` cells, `tabular-nums`, key
  columns from the registry visible by default, sticky first column, column tooltips.
- Checkboxes only when bulk actions exist.

## 5. Forms and feedback

- Every input has a `FieldLabel`. Placeholder is an example value, never an instruction and never
  "e.g." (`placeholder="Search projects…"`, `placeholder="sk-…"`).
- Input by intent: up to four options `ToggleGroup` (`features/settings/panes.tsx` theme), more `Select`, long or
  searchable lists `Combobox` (`features/runs/detail/ConfigTab.tsx`). Booleans `Switch`.
- Over five fields: rest under a `Collapsible` "Advanced". Password inputs get a show/hide toggle
  in an `InputGroup` and live requirement feedback.
- Dialog forms are a `<form onSubmit>` so Enter submits, autofocus the first field, carry a Cancel
  button, disable submit until valid, show `Loader2` in the submit while pending (`features/projects/dialogs.tsx`).
  Labels above fields, one column; mark the uncommon case "(optional)" in the label, muted. A
  `FieldError` replaces the `FieldDescription` it contradicts rather than stacking under it.
- Validation: field-scoped errors inline via `FieldError` + `aria-invalid`, expanding the section that
  holds the field. Everything else through `showApiError` (`src/lib/api/queries/`).
- Three doors for a failure: a failed read goes to the nearest `QueryBoundary`, a failed write to
  `showApiError` as a toast, a field-scoped rejection inline in `FieldError`. A 403 reads the same
  inline and in a toast, since both show the server's message. Components outside `lib/api/` import
  `toast` from `@/lib/api/queries`, never from `sonner`.
- Success: `toast.success` from the mutation hook in `queries/` when nothing visible changes (create,
  delete, password change) or the change affects who can see or do what (visibility, role). In-place
  edits and toggles whose result is on screen (rename, assign, promote, settings saved) do not toast.
- Confirms: consequence in one sentence, confirm button verb + noun ("Delete project"), cancel names the
  safe path ("Keep project"), dialog stays open in a loading state until the mutation settles
  (`ConfirmDialog.tsx`). Cascading deletes state the blast radius as a `ConsequenceList` (counted rows,
  first names, "+N more").

## 6. Copy

- Sentence case everywhere. No ALL CAPS, no `uppercase tracking-wide` section labels; use
  `text-xs font-medium text-muted-foreground` (`shell/SidebarExplorer.tsx`).
- CTAs are verb + noun with one concrete verb per action app-wide: Create (project, user, report,
  account), Import (network), Open (folder, project, run, report, chat), Start (chat), Delete, Save,
  Rename, Cancel run, Copy, Download, Edit, Stop, Send, Browse, Reload, Retry, Sign in, Log out,
  Change password, Reset password, Approve, Reject, Enable, Disable, Unregister. The issue that adds
  a run-start CTA adds its verb here.
  Never "New X", never "Add" as a creation verb ("Add to X" and "Add member" append and are allowed),
  never bare "OK", "Retry" not "Try again". The `cta-copy` lint rule (`lint/cta-copy.ts`) enforces "New X"
  and "OK".
- Enums and API values pass through `humanize()` (`src/lib/format.ts`) or the label maps in
  `components/run-status.tsx`, labels in `RUN_STATUS_LABEL` from `lib/run-status.ts`. Never render a raw enum.
- PyPSA identifiers (component class names, attribute names, statistic keys) are shown as PyPSA
  and the record serve them: neither renamed by hand nor sentence-cased. `humanize()` and the
  label maps stay the path for the app's own enums.
  PyPSA display names and descriptions (statistic names, attribute and component descriptions)
  come from the API, never from app-side label maps.
- Plain language at primary surfaces. One clause, no tool names (Snakemake, runner, env vars) in
  page subtitles or empty states.
- Numbers carry units (kV, MW, EUR) and `tabular-nums`. Dates through `components/date-time.tsx`.

## 7. Motion

- No entrance or stagger animation on page content, tables, or panels.
- Overlays keep the shadcn `tw-animate-css` defaults (`src/index.css` line 3).
- Transitions only on color, opacity, transform, 120 to 200 ms (`transition-colors`,
  `transition-opacity` in `features/assistant/ChatMessage.tsx`). `animate-spin` for spinners, `animate-pulse` for skeletons.
- Exempt: the reply logo's thinking pulse and closing spin (`features/assistant/ThinkingLogo.tsx`),
  replaced by the static logo and a muted `Thinking…` under `prefers-reduced-motion`.

## 8. Accessibility and responsive

- Every icon-only button has `aria-label` (`ProjectsListPage.tsx` row menu).
- Every clickable row is keyboard-activatable (`list-controls.tsx`, `list-rows.tsx`).
- Status is never color alone: distinct glyph + label, `aria-label` on dots (`components/run-status.tsx`).
- Focus indicator is `--ring` at full strength, 3:1 or better against every surface token in both schemes (the ring contrast test), never `/50`. The default is the global `:focus-visible` outline in the base stylesheet (2px solid, 2px outside); the stock `ui/` primitives keep their 3px halo and take the same colour from the unlayered `[data-slot]` rule there, `aria-invalid` excepted. `outline-none` or `outline-hidden` only where a ring width (`focus-visible:ring-2`) or an outline style (`focus-visible:outline-solid`; in Tailwind v4 `outline-2` alone stays suppressed) on the same element replaces it (lint rule `focus-pairing`, `lint/focus-pairing.ts`); a justified exception carries a disable comment with its reason. A row, tab or tile inside a clipped container insets the indicator (`-outline-offset-2` or `ring-inset`). A control whose fill equals `--ring` (the `default` button) offsets its ring by 2px in `--background` so it does not merge with the fill.
- Every text/background pair is a token pair that passes AA in both schemes (`src/index.css` header
  comment).
- Below `md`, secondary columns hide (`hidden md:table-cell`) and side panels close.
- `document.title` reflects the focused tab or page.

## 9. Forbidden

- Gradients, hero sections, heading-over-three-cards, marketing layouts. Exempt: `features/auth/*Page.tsx` keep the shadcn login split (brand panel
  `lg:block`, `text-2xl font-bold` title, centered intro); the section bar's trailing fade
  (`[data-section-bar]::after` in `src/index.css`), masking its scrollable cut edge.
- Decorative icons, decorative badges, sparkline squiggles, emoji.
- Raw palette colors, hex or oklch in `className`, `dark:` raw colors, `text-white`.
- Arbitrary pixel sizes, radii outside the token set, mixed radii on one surface, nesting that breaks
  outer = inner + padding.
- New fonts, `font-bold` outside `features/auth/*Page.tsx`, `text-3xl` and up, ALL CAPS.
- `shadow-md` and up on cards or page content.
- Bare `z-N`, `-z-N` or `z-[…]` outside `ui/`.
- Cards inside cards, bordered section wrappers, more than one primary button per view.
- Untouched shadcn defaults the app overrides: `Card` around a `Table` without `gap-0 py-0`; `Empty` in a
  table without `border-0 py-0`; section `TabsList` without `variant="line"`; `bg-transparent` on inputs
  (`src/index.css` fills them); row menu triggers that are not `size-7` in a table, or not `Row`'s
  `menu` in a panel list; raw `size-*` overrides on an icon button.
- Hand-rolled tables, menus, dialogs, toasts, tooltips, empty states, spinners.
- Multiple inline row actions, checkboxes without bulk actions, dropdowns for four or fewer options.
- Centered multi-line text, toasts for in-place edits, raw exception text as an error headline, raw enums.
- Entrance animations on content.

## 10. Reference screens

New screens must match one of these (`src/App.tsx` route table):

- `/projects` list page: `features/projects/ProjectsListPage.tsx`
- `/projects/:projectId/runs/:runId` run tab: `features/runs/RunPage.tsx`
- settings dialog: `features/settings/SettingsDialog.tsx`, opened only through `openSettings` (the sidebar's Settings button); `/settings` renders NotFound

Screenshots (`frontend/screenshots/<route>-{light,dark}.png`, 1440px wide) would be captured as these screens;
the three components above are the reference.
