/**
 * The current project's explorer: five foldable categories, Networks, Runs,
 * Reports, Chats and Files, always present so the layout is stable and the
 * Chats plus stays reachable even with nothing in it. Files holds the workdir
 * tree, whose rows open as file tabs. Renders nothing off a project route or
 * while the sidebar is collapsed.
 */
import { useMemo, useState } from "react"
import { ChevronDown, ChevronRight, FileText, MessageSquare, Plus } from "lucide-react"
import { matchPath, useLocation } from "react-router"
import { Row } from "@/components/list-rows"
import { PypsaIcon } from "@/components/PypsaIcon"
import { RunStatusDot } from "@/components/run-status"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { RenameInput, requestNewChat } from "@/features/assistant"
import { WorkdirTree } from "@/features/projects"
import {
  useDeleteAgentSession,
  useProject,
  useProjectContents,
  useUpdateAgentSession,
  useWorkdirDir,
} from "@/lib/api/queries"
import { useOpenInProject } from "@/lib/open"
import { canEdit } from "@/lib/roles"
import { runLabel } from "@/lib/run-label"
import { groupsOf, tabKey, useTabStore, type TabDescriptor } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/**
 * A foldable explorer category. The heading toggles the fold, shared across
 * projects via the layout store, and shows its item count only while folded so
 * a shut category never hides that it holds something. `action` is an optional
 * control next to the heading (the Chats category's new-chat plus) that never
 * toggles the fold.
 */
function Category({
  title,
  count,
  action,
  children,
}: {
  title: string
  count: number
  action?: React.ReactNode
  children: React.ReactNode
}) {
  const folded = useWorkspaceLayout((s) => s.foldedCategories.includes(title))
  const toggle = useWorkspaceLayout((s) => s.toggleCategory)
  return (
    <div className="group flex flex-col">
      <div className="flex h-6 shrink-0 items-center gap-1 px-2">
        <button
          type="button"
          aria-expanded={!folded}
          onClick={() => toggle(title)}
          className="flex flex-1 items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          {folded ? <ChevronRight className="size-3" /> : <ChevronDown className="size-3" />}
          <span>{title}</span>
          {folded && <span className="ml-1 font-normal tabular-nums opacity-70">{count}</span>}
        </button>
        {action}
      </div>
      {!folded && children}
    </div>
  )
}

/**
 * The tabs on screen right now, one per editor group. Split view shows two at
 * once, and the tree marks both rather than picking a winner.
 */
function useVisibleKeys(): Set<string> {
  const groups = useTabStore(groupsOf)
  return useMemo(() => new Set(groups.flatMap((g) => (g.activeKey ? [g.activeKey] : []))), [groups])
}

/** The Chats heading's new-chat control, hidden for a viewer via its caller. */
function NewChatButton({ projectId }: { projectId: string }) {
  return (
    <button
      type="button"
      aria-label="New chat"
      onClick={() => requestNewChat(projectId)}
      className="flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground opacity-0 hover:bg-list-item-hover hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
    >
      <Plus className="size-3.5" />
    </button>
  )
}

/**
 * One chat row. Rename swaps the row for an inline input and commits through
 * the session patch endpoint; Delete fires straight away. Both live behind a
 * right-click context menu.
 */
function ChatRow({
  projectId,
  session,
  active,
}: {
  projectId: string
  session: { id: string; name: string }
  active: boolean
}) {
  const [renaming, setRenaming] = useState(false)
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const show = useWorkspaceLayout((s) => s.show)
  const rename = useUpdateAgentSession(session.id)
  const deleteSession = useDeleteAgentSession()

  if (renaming) {
    return (
      <div className="px-5 py-0.5">
        <RenameInput
          initial={session.name}
          onDone={(value) => {
            setRenaming(false)
            const name = value?.trim()
            if (name && name !== session.name) rename.mutate({ name })
          }}
        />
      </div>
    )
  }

  return (
    <ContextMenu>
      <ContextMenuTrigger>
        <Row
          active={active}
          onClick={() => {
            setActiveSession(projectId, session.id)
            show("chat")
          }}
          icon={<MessageSquare className="size-3.5 shrink-0 text-muted-foreground" />}
          label={session.name}
          title={session.name}
        />
      </ContextMenuTrigger>
      <ContextMenuContent>
        <ContextMenuItem onClick={() => setRenaming(true)}>Rename</ContextMenuItem>
        <ContextMenuItem onClick={() => deleteSession.mutate(session.id)}>Delete</ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  )
}

export function SidebarExplorer({ expanded }: { expanded: boolean }) {
  const { pathname } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data } = useProjectContents(projectId)
  const { data: project } = useProject(projectId)
  const { data: workdir } = useWorkdirDir(projectId, "")
  const open = useOpenInProject(projectId)
  const visible = useVisibleKeys()
  const activeSessions = useWorkspaceLayout((s) => s.activeSessions)

  if (!expanded || !projectId) return null

  const networks = (data?.networks ?? []).map((n) => ({
    desc: { kind: "network", networkId: n.id } as TabDescriptor,
    label: n.name ?? n.id,
  }))
  const reports = (data?.reports ?? []).map((r) => ({
    desc: { kind: "report", reportId: r.id } as TabDescriptor,
    label: r.name,
  }))
  const runs = data?.runs ?? []
  const sessions = data?.sessions ?? []
  const canPromote = !!project && canEdit(project.effective_role)
  // The tree mounts only once the root listing holds something, the same gate
  // the old project tree body applied: a workdir with no clone yet has nothing
  // to expand, and the category's heading still says so with its count.
  const files = workdir?.entries?.length ?? 0

  return (
    <div className="flex flex-col">
      <Category title="Networks" count={networks.length}>
        {networks.map((row) => {
          const key = tabKey(row.desc)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(row.desc)}
              icon={<PypsaIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              label={row.label}
              title={row.label}
            />
          )
        })}
      </Category>
      <Category title="Runs" count={runs.length}>
        {runs.map((run) => {
          const desc = { kind: "run", runId: run.id } as TabDescriptor
          const key = tabKey(desc)
          const label = runLabel(run.configfile, run.workflow)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(desc)}
              icon={<RunStatusDot status={run.status} />}
              label={label}
              title={label}
            />
          )
        })}
      </Category>
      <Category title="Reports" count={reports.length}>
        {reports.map((row) => {
          const key = tabKey(row.desc)
          return (
            <Row
              key={key}
              active={visible.has(key)}
              onClick={() => open(row.desc)}
              icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
              label={row.label}
              title={row.label}
            />
          )
        })}
      </Category>
      <Category
        title="Chats"
        count={sessions.length}
        action={!!project && canEdit(project.effective_role) && <NewChatButton projectId={projectId} />}
      >
        {sessions.map((session) => (
          <ChatRow
            key={session.id}
            projectId={projectId}
            session={session}
            active={session.id === activeSessions[projectId]}
          />
        ))}
      </Category>
      <Category title="Files" count={files}>
        {files > 0 && (
          <WorkdirTree
            projectId={projectId}
            openDiff={() => open({ kind: "changes" })}
            openFile={(path) => open({ kind: "file", path })}
            canPromote={canPromote}
          />
        )}
      </Category>
    </div>
  )
}
