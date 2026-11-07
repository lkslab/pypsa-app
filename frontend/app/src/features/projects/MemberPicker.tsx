/**
 * Resolves a user to add to a project: a searchable combobox when
 * `sharing.memberLookup` is on, a plain identity field otherwise. Picking a
 * combobox option only marks it chosen, so the caller confirms with its own
 * Add button; the plain field's `onPick` fires immediately once it resolves
 * the typed text.
 */
import { type ReactNode, useState } from "react"
import { Button } from "@/components/ui/button"
import { Combobox } from "@/components/ui/combobox"
import { Input } from "@/components/ui/input"
import type { UserPublicResponse } from "@/lib/api/types"
import { lookupMember, showApiError, useMemberLookup, toast } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"

export interface MemberPickerProps {
  projectId: string
  onPick: (user: UserPublicResponse) => void
  disabled?: boolean
  /** Rendered between the input and its Add button when lookup is off. */
  beforeAdd?: ReactNode
}

export function MemberPicker({ projectId, onPick, disabled, beforeAdd }: MemberPickerProps) {
  const { sharing } = useAuth()
  return sharing.memberLookup ? (
    <LookupPicker projectId={projectId} onPick={onPick} disabled={disabled} />
  ) : (
    <PlainPicker projectId={projectId} onPick={onPick} disabled={disabled} beforeAdd={beforeAdd} />
  )
}

/** The default: a searchable combobox over the substring-matched lookup. */
function LookupPicker({ projectId, onPick, disabled }: MemberPickerProps) {
  const [query, setQuery] = useState("")
  const [pickedId, setPickedId] = useState<string | null>(null)
  const { data } = useMemberLookup(projectId, query)
  const users = data?.data ?? []
  const options = users.map((u) => ({ value: u.id, label: u.username }))

  return (
    <Combobox
      options={options}
      value={pickedId}
      onSelect={(value) => {
        const user = users.find((u) => u.id === value)
        if (!user) return
        setPickedId(value)
        onPick(user)
      }}
      onQueryChange={setQuery}
      // The lookup endpoint already narrowed the list, a client-side refilter
      // on top of it would just risk dropping a match the server returned.
      filter={() => true}
      placeholder="Search by username…"
      emptyText={query.trim().length < 2 ? "Type to search…" : "No users found."}
      aria-label="Add member"
      disabled={disabled}
      className={cn("w-full", disabled && "opacity-50")}
    />
  )
}

/** Lookup off: no list to browse, so the caller types the exact identity. */
function PlainPicker({ projectId, onPick, disabled, beforeAdd }: MemberPickerProps) {
  const [text, setText] = useState("")
  const [pending, setPending] = useState(false)

  const add = async () => {
    const q = text.trim()
    if (!q) return
    setPending(true)
    try {
      const [user] = await lookupMember(projectId, q)
      if (!user) {
        toast.error("No user with that name or email")
        return
      }
      onPick(user)
      setText("")
    } catch (err) {
      showApiError(err)
    } finally {
      setPending(false)
    }
  }

  return (
    <div className="flex flex-1 items-center gap-2">
      <Input
        aria-label="Username or email"
        placeholder="Username or email"
        value={text}
        disabled={disabled || pending}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault()
            void add()
          }
        }}
      />
      {beforeAdd}
      <Button
        type="button"
        variant="outline"
        disabled={disabled || pending || !text.trim()}
        onClick={() => void add()}
      >
        Add member
      </Button>
    </div>
  )
}
