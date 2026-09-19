/**
 * Editing a backend's allowlist: an empty list means every member may use the
 * backend, so this dialog's whole job is turning a checked set of users into
 * that list (or clearing it back to empty) and PUTting it atomically.
 */
import { useEffect, useState } from "react"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useAdminBackends, useAdminUsers, useSetBackendAllowlist } from "@/lib/api/queries"

export function BackendAllowlistDialog({
  backendId,
  label,
  open,
  onOpenChange,
}: {
  backendId: string
  label: string
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { data: backends, isLoading: backendsLoading } = useAdminBackends()
  const { data: userList, isLoading: usersLoading } = useAdminUsers()
  const setAllowlist = useSetBackendAllowlist()

  const backend = backends?.find((b) => b.id === backendId)
  const users = userList?.data ?? []

  const [checked, setChecked] = useState<Set<string> | null>(null)
  const [filter, setFilter] = useState("")

  // Seeds the checked set once the backend's current allowlist has loaded;
  // `checked` then stays the source of truth for the rest of the dialog's life.
  useEffect(() => {
    if (backend && checked === null) {
      setChecked(new Set(backend.allowlist_user_ids))
    }
  }, [backend, checked])

  const toggle = (userId: string, isChecked: boolean) => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (isChecked) next.add(userId)
      else next.delete(userId)
      return next
    })
  }

  const query = filter.trim().toLowerCase()
  const filteredUsers = query
    ? users.filter(
        (u) => u.username.toLowerCase().includes(query) || (u.email ?? "").toLowerCase().includes(query),
      )
    : users

  const save = () => {
    setAllowlist.mutate(
      { backendId, userIds: [...(checked ?? new Set())] },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  const loading = backendsLoading || usersLoading || checked === null

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit access to “{label}”</DialogTitle>
          <DialogDescription>Empty list: every member may use this backend.</DialogDescription>
        </DialogHeader>
        {loading ? (
          <Spinner className="py-8" />
        ) : (
          <div className="flex flex-col gap-3">
            <Input
              placeholder="Search by username or email…"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
            <ul className="flex max-h-72 flex-col gap-0.5 overflow-y-auto">
              {filteredUsers.map((u) => (
                <li key={u.id}>
                  <label className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-muted/50">
                    <Checkbox
                      aria-label={u.username}
                      checked={checked?.has(u.id) ?? false}
                      onCheckedChange={(isChecked) => toggle(u.id, isChecked)}
                    />
                    <span className="flex-1 truncate font-medium">{u.username}</span>
                    {u.email && (
                      <span className="truncate text-xs text-muted-foreground">{u.email}</span>
                    )}
                  </label>
                </li>
              ))}
              {filteredUsers.length === 0 && (
                <li className="py-4 text-center text-sm text-muted-foreground">No users match.</li>
              )}
            </ul>
          </div>
        )}
        <DialogFooter className="md:justify-between">
          <Button type="button" variant="outline" onClick={() => setChecked(new Set())} disabled={loading}>
            Clear
          </Button>
          <div className="flex flex-col-reverse gap-2 md:flex-row">
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
            <Button
              type="button"
              className="min-w-24"
              disabled={loading || setAllowlist.isPending}
              onClick={save}
            >
              Save
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
