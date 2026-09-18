/**
 * Resolves a user to add to a project. With `sharing.memberLookup` on, this is
 * the shared `Combobox` fed by a live substring search, picking an option just
 * marks it chosen — `onPick` fires once the caller's own "Add" confirms it. With
 * lookup off, there is no list to browse, so the widget degrades to a plain
 * "Username or email" field with its own inline Add that resolves the exact
 * text through the same endpoint and reports the single match, or toasts when
 * there isn't one.
 */
import { useState } from "react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Combobox } from "@/components/ui/combobox"
import { Input } from "@/components/ui/input"
import type { UserPublicResponse } from "@/lib/api/client"
import { lookupMember, useMemberLookup } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"

export interface MemberPickerProps {
  projectId: string
  onPick: (user: UserPublicResponse) => void
  disabled?: boolean
}

export function MemberPicker({ projectId, onPick, disabled }: MemberPickerProps) {
  const { sharing } = useAuth()
  return sharing.memberLookup ? (
    <LookupPicker projectId={projectId} onPick={onPick} disabled={disabled} />
  ) : (
    <PlainPicker projectId={projectId} onPick={onPick} disabled={disabled} />
  )
}

/** The default: a searchable combobox over the substring-matched lookup. */
function LookupPicker({ projectId, onPick, disabled }: MemberPickerProps) {
  const [query, setQuery] = useState("")
  const [pickedId, setPickedId] = useState<string | null>(null)
  const { data } = useMemberLookup(projectId, query, true)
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
      className={disabled ? "pointer-events-none opacity-50" : undefined}
    />
  )
}

/** Lookup off: no list to browse, so the caller types the exact identity. */
function PlainPicker({ projectId, onPick, disabled }: MemberPickerProps) {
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
      <Button type="button" variant="outline" disabled={disabled || pending || !text.trim()} onClick={() => void add()}>
        Add
      </Button>
    </div>
  )
}
