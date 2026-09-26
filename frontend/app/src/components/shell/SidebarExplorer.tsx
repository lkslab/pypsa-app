/**
 * The current project's explorer. A filter box with a sort menu beside it,
 * then two foldable categories, Networks and Reports, both uncapped. A query
 * narrows both at once with matches highlighted. Renders nothing off a
 * project route or while the sidebar is collapsed.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { ArrowUpDown, ChevronDown, ChevronRight, FileText, MoreHorizontal, Pencil, Plus } from "lucide-react"
import { matchPath, useLocation } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Row } from "@/components/list-rows"
import { PypsaIcon } from "@/components/PypsaIcon"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group"
import { Kbd } from "@/components/ui/kbd"
import { Spinner } from "@/components/ui/spinner"
import { createProjectReport, usePendingImports, useProject, useProjectContents } from "@/lib/api/queries"
import { isTypingTarget } from "@/lib/keys"
import { useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { activeEntry, focusedGroup, tabKey, useTabStore, type TabDescriptor } from "@/stores/tabs"
import { showDialog } from "@/stores/dialogs"
import { EXPLORER_SORT_LABEL, EXPLORER_SORTS, useWorkspaceLayout, type ExplorerSort } from "@/stores/workspace-layout"
import { matchRanges, sortItems } from "./explorer-filter"
import { Highlight } from "./Highlight"

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store. The item count sits outside the heading
 * button, always visible, so the button's accessible name stays the bare
 * title. `forceFolded` renders folded (a zero-match filter) without touching
 * the stored fold. `action` is an optional hover control next to the heading
 * that never toggles the fold.
 */
function Category({
  title,
  count,
  forceFolded,
  action,
  children,
}: {
  title: string
  count: number
  forceFolded?: boolean
  action?: ReactNode
  children: ReactNode
}) {
  const storeFolded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  const folded = forceFolded || storeFolded
  const headingId = `explorer-category-${title}`
  return (
    <div className="flex flex-col" role="group" aria-labelledby={headingId}>
      <div className="group/category flex h-6 shrink-0 items-center gap-1 px-2">
        <button
          id={headingId}
          type="button"
          aria-expanded={!folded}
          // A zero-match filter renders folded without touching the stored fold
          // (forceFolded); a click here must not silently flip that stored
          // value, since visually nothing changed - it would only surface once
          // the filter clears.
          onClick={() => {
            if (!forceFolded) toggle(title)
          }}
          className="flex flex-1 items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          {folded ? <ChevronRight className="size-3" /> : <ChevronDown className="size-3" />}
          <span>{title}</span>
        </button>
        <span className="text-xs font-normal tabular-nums text-muted-foreground opacity-70">{count}</span>
        {action}
      </div>
      {!folded && children}
    </div>
  )
}

/** A category heading's hover-revealed action, e.g. Import network or New report. */
function CategoryAction({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={label}
      onClick={onClick}
      className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover/category:opacity-100"
    >
      <Plus className="size-3.5" />
    </button>
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const { data: project } = useProject(projectId)
  const pending = usePendingImports(projectId)
  const open = useOpenInProject(projectId)
  const activeKey = useTabStore((s) => activeEntry(focusedGroup(s))?.key)
  const explorerSort = useWorkspaceLayout((s) => s.explorerSort)
  const setExplorerSort = useWorkspaceLayout((s) => s.setExplorerSort)

  const [query, setQuery] = useState("")
  const filterRef = useRef<HTMLInputElement>(null)

  // The query is component state, never persisted, and starts fresh on every project.
  useEffect(() => {
    setQuery("")
  }, [projectId])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return
      e.preventDefault()
      filterRef.current?.focus()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  if (!expanded || !projectId) return null

  const trimmedQuery = query.trim()
  const filtering = trimmedQuery !== ""

  const networks = data?.networks ?? []
  const reports = data?.reports ?? []

  const sortedNetworks = sortItems(networks, explorerSort, { label: (n) => n.name ?? n.id, createdAt: (n) => n.created_at })
  const sortedReports = sortItems(reports, explorerSort, {
    label: (r) => r.name,
    createdAt: (r) => r.created_at,
    modifiedAt: (r) => r.updated_at,
  })

  const shownPending = filtering ? pending.filter((p) => matchRanges(p.label, trimmedQuery).length > 0) : pending
  const shownNetworks = filtering
    ? sortedNetworks.filter((n) => matchRanges(n.name ?? n.id, trimmedQuery).length > 0)
    : sortedNetworks
  const shownReports = filtering ? sortedReports.filter((r) => matchRanges(r.name, trimmedQuery).length > 0) : sortedReports

  const networksCount = shownPending.length + shownNetworks.length
  const reportsCount = shownReports.length

  const editable = !!project && canEdit(project.effective_role)

  return (
    <div className="flex flex-col">
      <div className="flex items-center gap-1 px-2 py-1">
        <InputGroup className="h-7">
          <InputGroupInput
            ref={filterRef}
            aria-label="Filter project"
            placeholder="Filter project"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Escape") return
              setQuery("")
              e.currentTarget.blur()
            }}
            className="text-xs"
          />
          <InputGroupAddon align="inline-end">
            <Kbd>/</Kbd>
          </InputGroupAddon>
        </InputGroup>
        <DropdownMenu>
          <DropdownMenuTrigger render={<IconButton label="Sort" variant="ghost" size="icon-xs" />}>
            <ArrowUpDown className="size-3.5" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="min-w-48">
            <DropdownMenuRadioGroup value={explorerSort} onValueChange={(v) => setExplorerSort(v as ExplorerSort)}>
              <DropdownMenuLabel>Sort by</DropdownMenuLabel>
              {EXPLORER_SORTS.map((sort) => (
                <DropdownMenuRadioItem key={sort} value={sort}>
                  {EXPLORER_SORT_LABEL[sort]}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      <Category
        title="Networks"
        count={networksCount}
        forceFolded={filtering && networksCount === 0}
        action={
          editable && (
            <CategoryAction
              label="Import network"
              onClick={() => showDialog({ kind: "uploadNetwork", projectId })}
            />
          )
        }
      >
        {shownPending.map((p) => (
          <Row
            key={p.key}
            disabled
            icon={<Spinner delay={0} className="size-3.5" />}
            label={<Highlight text={p.label} query={trimmedQuery} />}
            subtitle="Importing…"
            title={p.label}
          />
        ))}
        {shownNetworks.map((n) => {
          const desc: TabDescriptor = { kind: "network", networkId: n.id }
          const key = tabKey(desc)
          const label = n.name ?? n.id
          return (
            <Row
              key={key}
              active={key === activeKey}
              onClick={() => open(desc)}
              icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              label={<Highlight text={label} query={trimmedQuery} />}
              title={label}
              trailing={
                editable && (
                  // The menu sits inside the row's click target, so its
                  // clicks must not also open the network's tab.
                  <div onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
                    <DropdownMenu>
                      <DropdownMenuTrigger
                        render={
                          <button
                            type="button"
                            aria-label={`Actions for ${label}`}
                            className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover/item:opacity-100 data-popup-open:opacity-100"
                          />
                        }
                      >
                        <MoreHorizontal className="size-3.5" />
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem
                          onClick={() => showDialog({ kind: "renameNetwork", id: n.id, name: n.name ?? null })}
                        >
                          <Pencil className="size-4" />
                          Rename
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </div>
                )
              }
            />
          )
        })}
      </Category>

      <Category
        title="Reports"
        count={reportsCount}
        forceFolded={filtering && reportsCount === 0}
        action={
          editable && (
            <CategoryAction
              label="New report"
              onClick={() => {
                void createProjectReport(projectId).then((report) => {
                  if (report) open({ kind: "report", reportId: report.id })
                })
              }}
            />
          )
        }
      >
        {shownReports.map((r) => {
          const desc: TabDescriptor = { kind: "report", reportId: r.id }
          const key = tabKey(desc)
          return (
            <Row
              key={key}
              active={key === activeKey}
              onClick={() => open(desc)}
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={<Highlight text={r.name} query={trimmedQuery} />}
              title={r.name}
            />
          )
        })}
      </Category>
    </div>
  )
}
