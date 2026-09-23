/**
 * The chat-history trigger and its popover: a search box over the project's
 * sessions grouped by day, hand-rolled (not the Autocomplete-based `Command`)
 * because a row hosts a nested overflow menu and an inline rename input, both
 * of which the Autocomplete's own key handling would swallow.
 */
import { type KeyboardEvent, useEffect, useMemo, useState } from "react"
import { Check, ChevronDown, Ellipsis, MessageSquare, Pencil, Trash2 } from "lucide-react"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { IconButton } from "@/components/icon-button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { useUpdateAgentSession } from "@/lib/api/queries"
import { dayGroupLabel } from "@/lib/format"
import { cn } from "@/lib/utils"
import { showDialog } from "@/stores/dialogs"
import { RenameInput } from "./RenameInput"

export interface ChatHistorySession {
  id: string
  name: string
  updated_at: string
}

const optionId = (id: string) => `chat-history-option-${id}`

export function ChatHistoryPopover({
  sessions,
  activeId,
  title,
  canEdit,
  onSelect,
}: {
  sessions: ChatHistorySession[]
  activeId: string | undefined
  title: string
  canEdit: boolean
  onSelect: (id: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  const [highlighted, setHighlighted] = useState(0)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return q ? sessions.filter((s) => s.name.toLowerCase().includes(q)) : sessions
  }, [sessions, query])

  // Highlight resets to the active row whenever the list opens or the filter changes.
  useEffect(() => {
    if (!open) return
    const index = filtered.findIndex((s) => s.id === activeId)
    setHighlighted(index >= 0 ? index : 0)
  }, [open, filtered, activeId])

  const groups = useMemo(() => {
    const order: string[] = []
    const rowsByLabel = new Map<string, ChatHistorySession[]>()
    for (const s of filtered) {
      const label = dayGroupLabel(s.updated_at)
      if (!rowsByLabel.has(label)) {
        rowsByLabel.set(label, [])
        order.push(label)
      }
      rowsByLabel.get(label)?.push(s)
    }
    return order.map((label) => ({ label, rows: rowsByLabel.get(label) ?? [] }))
  }, [filtered])

  const select = (id: string) => {
    onSelect(id)
    setOpen(false)
  }

  const onSearchKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault()
      setHighlighted((i) => Math.min(i + 1, filtered.length - 1))
    } else if (e.key === "ArrowUp") {
      e.preventDefault()
      setHighlighted((i) => Math.max(i - 1, 0))
    } else if (e.key === "Enter") {
      e.preventDefault()
      const row = filtered[highlighted]
      if (row) select(row.id)
    }
  }

  const highlightedRow = filtered[highlighted]

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger className="flex min-w-0 items-center gap-1 rounded-sm outline-hidden focus-visible:ring-3 focus-visible:ring-ring/50">
        <span data-testid="active-session-name" className="truncate text-panel font-medium">
          {title}
        </span>
        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
      </PopoverTrigger>
      <PopoverContent align="start" className="w-80 p-0">
        <div className="p-2 pb-1.5">
          <Input
            autoFocus
            aria-label="Search chats"
            aria-activedescendant={highlightedRow ? optionId(highlightedRow.id) : undefined}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={onSearchKeyDown}
            placeholder="Search chats"
          />
        </div>
        <ul role="listbox" aria-label="Chats" className="max-h-80 overflow-y-auto px-1">
          {sessions.length === 0 ? (
            <li className="px-2 py-4 text-center text-sm text-muted-foreground">No chats yet</li>
          ) : filtered.length === 0 ? (
            <li className="px-2 py-4 text-center text-sm text-muted-foreground">No chats match</li>
          ) : (
            groups.map((group) => (
              <li key={group.label} role="group" aria-labelledby={`chat-history-group-${group.label}`}>
                <div
                  id={`chat-history-group-${group.label}`}
                  className="px-2 py-1 text-xs font-medium text-muted-foreground"
                >
                  {group.label}
                </div>
                <ul>
                  {group.rows.map((row) => (
                    <HistoryRow
                      key={row.id}
                      session={row}
                      active={row.id === activeId}
                      highlighted={row.id === highlightedRow?.id}
                      canEdit={canEdit}
                      onSelect={() => select(row.id)}
                      onClosePopover={() => setOpen(false)}
                    />
                  ))}
                </ul>
              </li>
            ))
          )}
        </ul>
        <div className="border-t border-chrome-border px-2 py-1.5 text-xs text-muted-foreground">
          All chats ({sessions.length})
        </div>
      </PopoverContent>
    </Popover>
  )
}

function HistoryRow({
  session,
  active,
  highlighted,
  canEdit,
  onSelect,
  onClosePopover,
}: {
  session: ChatHistorySession
  active: boolean
  highlighted: boolean
  canEdit: boolean
  onSelect: () => void
  onClosePopover: () => void
}) {
  const [renaming, setRenaming] = useState(false)
  const update = useUpdateAgentSession(session.id)

  // The Actions menu stays mounted across the rename toggle (only its trigger
  // hides), since closing it in the same commit that mounts RenameInput races
  // Base UI's own focus-restore against RenameInput's autoFocus and steals
  // focus back, firing a spurious blur that cancels the rename immediately.
  return (
    <li
      id={optionId(session.id)}
      role="option"
      aria-selected={active}
      onClick={renaming ? undefined : onSelect}
      className={cn(
        "group/row flex cursor-default items-center gap-1.5 rounded-md px-2 py-1.5 text-sm select-none",
        highlighted && "bg-muted",
      )}
    >
      {renaming ? (
        <div
          className="min-w-0 flex-1"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <RenameInput
            initial={session.name}
            onDone={(value) => {
              setRenaming(false)
              const name = value?.trim()
              if (name && name !== session.name) update.mutate({ name })
            }}
          />
        </div>
      ) : (
        <>
          <MessageSquare className="size-4 shrink-0 text-muted-foreground" />
          <span className="min-w-0 flex-1 truncate">{session.name}</span>
          {active && <Check className="size-4 shrink-0" aria-label="Active" />}
        </>
      )}
      {canEdit && (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <IconButton
                label={`Actions for ${session.name}`}
                className={cn(
                  "shrink-0 opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100",
                  renaming && "hidden",
                )}
                onClick={(e) => e.stopPropagation()}
              />
            }
          >
            <Ellipsis className="size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
            <DropdownMenuItem onClick={() => setRenaming(true)}>
              <Pencil className="size-4" />
              Rename
            </DropdownMenuItem>
            <DropdownMenuItem
              onClick={() => {
                showDialog({ kind: "deleteSession", id: session.id, label: session.name })
                onClosePopover()
              }}
            >
              <Trash2 className="size-4" />
              Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </li>
  )
}
