/** The current project's explorer, one foldable category per explorer kind. */
import { useQueryClient } from "@tanstack/react-query"
import { Fragment, useMemo, useState, type ReactNode } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { ChevronDown, ChevronRight, CircleAlert, Plus } from "lucide-react"
import { EmptyList } from "@/components/list-rows"
import { Badge } from "@/components/ui/badge"
import { Separator } from "@/components/ui/separator"
import { useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import {
  activeEntry,
  focusedGroup,
  groupsOf,
  kindOf,
  openTab,
  unseenLabels,
  useProjectId,
  useTabStore,
  useUnseenMap,
  type LinkRef,
  type RowMenuItem,
  type TabKindId,
} from "@/workspace"
import { useShellStore } from "./store"
import { ExplorerGroupHeader } from "./ExplorerGroupHeader"
import { ExplorerRow } from "./ExplorerRow"
import type { LinkSource } from "./explorer-links"
import {
  buildExplorer,
  EXPLORER_KINDS,
  type ExplorerRowModel,
  type ExplorerSectionModel,
  type KindList,
} from "./explorer-model"

/** A foldable explorer category, with the count outside the heading button so its accessible name stays the bare title. */
function Category({
  kind,
  title,
  folded,
  count,
  badge,
  actions,
  children,
}: {
  kind: TabKindId
  title: string
  folded: boolean
  count: number
  badge?: ReactNode
  actions: RowMenuItem[]
  children: ReactNode
}) {
  const toggle = useShellStore((s) => s.toggleFold)
  const headingId = `explorer-category-${title}`
  return (
    <div className="flex flex-col" role="group" aria-labelledby={headingId}>
      <div className="group/category flex h-6 shrink-0 items-center gap-1 px-2">
        <button
          id={headingId}
          type="button"
          aria-expanded={!folded}
          onClick={() => toggle(kind)}
          className="flex flex-1 items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          {folded ? <ChevronRight className="size-3" /> : <ChevronDown className="size-3" />}
          <span>{title}</span>
        </button>
        <span className="text-xs font-normal tabular-nums text-muted-foreground opacity-70">
          {count}
        </span>
        {badge}
        {actions.map((a) => (
          <button
            key={a.label}
            type="button"
            aria-label={a.label}
            onClick={a.onSelect}
            className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover/category:opacity-100"
          >
            <Plus className="size-3.5" />
          </button>
        ))}
      </div>
      {!folded && children}
    </div>
  )
}

/** The category's active count, red when its newest row failed. */
function CategoryBadge({ badge }: { badge: NonNullable<ExplorerSectionModel["badge"]> }) {
  const label = `${badge.active} active${badge.failed ? ", latest failed" : ""}`
  return (
    <Badge
      role="status"
      aria-label={label}
      size="sm"
      variant={badge.failed ? "destructive" : "default"}
    >
      {badge.active || <CircleAlert aria-hidden />}
    </Badge>
  )
}

const sameRef = (a: LinkRef | null, b: LinkRef) => a?.kind === b.kind && a.id === b.id

function ExplorerBody({ expanded }: { expanded: boolean }) {
  const projectId = useProjectId()
  const { data: project } = useProject(projectId)
  const pins = useShellStore((s) => (projectId ? s.pins[projectId] : undefined))
  const foldedKinds = useShellStore((s) => s.foldedKinds)
  const foldedGroups = useShellStore((s) => s.foldedGroups)
  const toggleGroupFold = useShellStore((s) => s.toggleGroupFold)
  const [expandedMore, setExpandedMore] = useState<ReadonlySet<string>>(new Set())
  const togglePin = useShellStore((s) => s.togglePin)
  const activeKey = useTabStore((s) => activeEntry(focusedGroup(s))?.key)
  const activeDesc = useTabStore((s) => activeEntry(focusedGroup(s))?.desc)
  const groups = useTabStore(groupsOf)
  const unseenMap = useUnseenMap()
  // Labels come from the kind's section declaration, which needs the open tab's descriptor.
  const unseen = useMemo(() => {
    const out: Record<string, readonly string[]> = {}
    for (const entry of groups.flatMap((g) => g.entries)) {
      const ids = unseenMap[entry.key]
      if (ids) out[entry.key] = unseenLabels(entry.desc, ids)
    }
    return out
  }, [groups, unseenMap])
  const [hovered, setHovered] = useState<LinkRef | null>(null)
  const [focused, setFocused] = useState<LinkRef | null>(null)

  // A fixed loop over a static table, so the hooks run in the same order every render.
  const lists: KindList[] = EXPLORER_KINDS.map((kind) => {
    const list = kind.explorer!.useList(projectId)
    return { kind: kind.id as TabKindId, ...list }
  })

  // Pointer wins over keyboard focus, which wins over the active tab.
  const live = hovered ?? focused
  const source: LinkSource | null = live
    ? { ...live, mode: "hover" }
    : activeDesc
      ? { kind: activeDesc.kind, id: kindOf(activeDesc).key(activeDesc), mode: "tab" }
      : null

  const queryClient = useQueryClient()
  const editable = !!project && canEdit(project.effective_role)
  const sections = useMemo(
    () =>
      projectId
        ? buildExplorer({
            projectId,
            lists,
            pins: pins ?? {},
            foldedKinds,
            foldedGroups,
            canEdit: editable,
            open: openTab,
            queryClient,
            activeKey,
            source,
            unseen,
          })
        : [],
    // `lists` is rebuilt each render; its contents change only with the queries.
    // oxfmt-ignore
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [projectId, ...lists.flatMap((l) => [l.items, l.unavailable, l.groupSource]), pins, foldedKinds, foldedGroups, editable, queryClient, activeKey, live, activeDesc, unseen],
  )

  if (!expanded || !projectId) return null

  const renderRow = (row: ExplorerRowModel) => {
    const content = row.note ? (
      <ExplorerRow
        key={row.key}
        disabled
        menu={row.menu}
        icon={row.icon}
        label={row.label}
        subtitle={row.note}
        title={row.title ?? row.label}
      />
    ) : (
      <ExplorerRow
        key={row.key}
        link={row.link}
        onLinkEnter={() => setHovered(row.ref)}
        onLinkLeave={() => setHovered((h) => (sameRef(h, row.ref) ? null : h))}
        onLinkFocus={() => setFocused(row.ref)}
        onLinkBlur={() => setFocused((f) => (sameRef(f, row.ref) ? null : f))}
        pin={{ pinned: row.pinned, onToggle: () => togglePin(projectId, row.ref.kind, row.ref.id) }}
        active={row.active}
        attention={row.attention}
        unseen={row.unseen}
        onClick={() => openTab(row.desc)}
        menu={row.menu}
        icon={row.icon}
        label={row.label}
        title={row.title ?? row.label}
        trailing={row.trailing}
      />
    )
    return content
  }

  return (
    // A row the pointer last entered can unmount without its own leave firing; leaving the
    // explorer always ends the hover.
    <div className="flex flex-col" onPointerLeave={() => setHovered(null)}>
      {sections.map((section) => (
        <Category
          key={section.kind}
          kind={section.kind}
          title={section.label}
          folded={section.folded}
          count={section.count}
          badge={section.badge && <CategoryBadge badge={section.badge} />}
          actions={section.actions}
        >
          {section.body.state === "empty" ? (
            <EmptyList>{section.body.message}</EmptyList>
          ) : section.body.state === "loading" ? null : (
            // One keyed array, so a row moving between pinned and unpinned keeps its focus.
            [
              ...section.body.pinned.map(renderRow),
              section.body.pinned.length > 0 &&
                (section.body.loose.length > 0 || section.body.groups.length > 0) && (
                  <Separator key="pinned-separator" className="my-0.5" />
                ),
              ...section.body.loose.map(renderRow),
              ...section.body.groups.map((group) =>
                group.foldable ? (
                  <Fragment key={group.key}>
                    <ExplorerGroupHeader
                      label={group.label}
                      icon={group.icon}
                      title={group.title}
                      folded={group.folded}
                      attention={group.attention}
                      menu={group.menu}
                      onToggle={() => toggleGroupFold(group.key, group.defaultFolded)}
                    />
                    {!group.folded && group.rows.map(renderRow)}
                    {!group.folded &&
                      group.more.length > 0 &&
                      (expandedMore.has(group.key) ? (
                        group.more.map(renderRow)
                      ) : (
                        <button
                          type="button"
                          onClick={() => setExpandedMore((s) => new Set(s).add(group.key))}
                          className="h-6 truncate pr-3 pl-8 text-left text-2xs text-muted-foreground hover:text-foreground"
                        >
                          {`${group.more.length} more`}
                        </button>
                      ))}
                  </Fragment>
                ) : (
                  <Fragment key={group.key}>
                    <div
                      className="truncate px-3 pt-1 font-mono text-2xs text-muted-foreground"
                      title={group.title ?? (group.label || "project root")}
                    >
                      {group.label || "/"}
                    </div>
                    {group.rows.map(renderRow)}
                  </Fragment>
                ),
              ),
            ]
          )}
        </Category>
      ))}
    </div>
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const projectId = useProjectId()
  return (
    <QueryBoundary resetKey={projectId} notFound={null}>
      <ExplorerBody expanded={expanded} />
    </QueryBoundary>
  )
}
