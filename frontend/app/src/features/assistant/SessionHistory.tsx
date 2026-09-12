/**
 * Full session history for the project assistant panel, in place of the old
 * flyout. A back-and-title header carries the Start chat action, a search box
 * narrows the project's sessions, and the rest group by age. Rows rename
 * inline or delete in place.
 */
import { useMemo, useRef, useState } from "react"
import { ArrowLeft, Pencil, Search, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { RunStatusDot } from "@/components/run-status"
import type { AgentSessionResponse, RunStatus } from "@/lib/api/client"
import {
  projectFilterQ,
  useAgentSessions,
  useDeleteAgentSession,
  useUpdateAgentSession,
} from "@/lib/api/queries"
import { relativeDateGroup, type DateGroup } from "@/lib/format"

const GROUP_ORDER: DateGroup[] = ["Today", "Yesterday", "Previous 7 days", "Older"]

export function SessionHistory({
  projectId,
  activeSessionId,
  creating,
  onBack,
  onNewChat,
  onPick,
}: {
  projectId: string
  activeSessionId?: string
  creating?: boolean
  onBack: () => void
  /** Omitted for a viewer, who reads every session in the project but starts none. */
  onNewChat?: () => void
  onPick: (sessionId: string) => void
}) {
  const [query, setQuery] = useState("")
  const { data: sessions } = useAgentSessions(projectFilterQ(projectId))
  const deleteSession = useDeleteAgentSession()

  // Newest first within each bucket, then split into the fixed group order so a
  // long history stays scannable. Empty groups drop out.
  const groups = useMemo(() => {
    const q = query.trim().toLowerCase()
    const matched = (sessions ?? [])
      .filter((s) => !q || s.name.toLowerCase().includes(q))
      .slice()
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
    const byGroup = new Map<DateGroup, AgentSessionResponse[]>()
    for (const s of matched) {
      const group = relativeDateGroup(s.updated_at)
      const rows = byGroup.get(group) ?? []
      rows.push(s)
      byGroup.set(group, rows)
    }
    return GROUP_ORDER.map((g) => [g, byGroup.get(g) ?? []] as const).filter(([, rows]) => rows.length)
  }, [sessions, query])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-chrome-border px-2">
        <IconButton label="Back to chat" onClick={onBack}>
          <ArrowLeft className="size-4" />
        </IconButton>
        <span className="min-w-0 flex-1 truncate text-panel font-medium">Chats</span>
        {onNewChat && (
          <Button size="sm" onClick={onNewChat} disabled={creating}>
            Start chat
          </Button>
        )}
      </div>
      <div className="shrink-0 border-b border-chrome-border px-2 py-1.5">
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search sessions…"
            aria-label="Search sessions"
            className="h-7 w-full rounded-md border border-input bg-background pr-2 pl-7 text-sm outline-hidden focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto py-1" role="list">
        {groups.length === 0 ? (
          <Empty className="border-0">
            <EmptyHeader>
              <EmptyTitle>No sessions found.</EmptyTitle>
            </EmptyHeader>
          </Empty>
        ) : (
          groups.map(([group, rows]) => (
            <div key={group}>
              <div className="px-3 pt-2 pb-1 text-xs font-medium text-muted-foreground">{group}</div>
              {rows.map((s) => (
                <SessionRow
                  key={s.id}
                  session={s}
                  active={s.id === activeSessionId}
                  onPick={() => onPick(s.id)}
                  onDelete={() => deleteSession.mutate(s.id)}
                />
              ))}
            </div>
          ))
        )}
      </div>
    </div>
  )
}

function SessionRow({
  session,
  active,
  onPick,
  onDelete,
}: {
  session: AgentSessionResponse
  active: boolean
  onPick: () => void
  onDelete: () => void
}) {
  const [editing, setEditing] = useState(false)
  const rename = useUpdateAgentSession(session.id)

  if (editing) {
    return (
      <div role="listitem" className="px-3 py-1.5">
        <RenameInput
          initial={session.name}
          onDone={(value) => {
            setEditing(false)
            const name = value?.trim()
            if (name && name !== session.name) rename.mutate({ name })
          }}
        />
      </div>
    )
  }

  return (
    <div
      role="listitem"
      data-active={active ? "true" : undefined}
      className="group/row flex items-center gap-2 px-3 py-1.5 hover:bg-list-item-hover data-[active=true]:bg-list-item-hover"
    >
      <button
        type="button"
        aria-label={session.name}
        onClick={onPick}
        className="flex min-w-0 flex-1 flex-col items-start text-left"
      >
        <span className="w-full truncate text-sm">{session.name}</span>
        <span className="text-xs text-muted-foreground">
          <DateTime value={session.updated_at} />
        </span>
      </button>
      {session.pending_run && <RunStatusDot status={session.pending_run.status as RunStatus} />}
      <IconButton
        label={`Rename ${session.name}`}
        type="button"
        size="icon-xs"
        className="opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100"
        onClick={() => setEditing(true)}
      >
        <Pencil className="size-3.5" />
      </IconButton>
      <IconButton
        label={`Delete ${session.name}`}
        type="button"
        size="icon-xs"
        className="opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100"
        onClick={onDelete}
      >
        <Trash2 className="size-3.5" />
      </IconButton>
    </div>
  )
}

/**
 * Edit-in-place for a session name. Enter and blur commit, Escape cancels, and
 * the caller drops an empty result.
 */
function RenameInput({
  initial,
  onDone,
}: {
  initial: string
  onDone: (value: string | null) => void
}) {
  const done = useRef(false)
  const finish = (value: string | null) => {
    if (done.current) return
    done.current = true
    onDone(value)
  }
  return (
    <input
      autoFocus
      defaultValue={initial}
      aria-label="Session name"
      className="w-full min-w-0 flex-1 rounded-sm border border-input bg-background px-1.5 py-0.5 text-sm outline-hidden"
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault()
          finish(e.currentTarget.value)
        } else if (e.key === "Escape") {
          e.preventDefault()
          finish(null)
        }
      }}
      onBlur={(e) => finish(e.currentTarget.value)}
    />
  )
}
