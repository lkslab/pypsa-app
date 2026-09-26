/**
 * A project's membership: who's on it, in what role, and — for an owner — the
 * controls to add, promote/demote or remove someone. Everyone else sees the
 * same list with the role read off as a badge, no controls.
 */
import { useState } from "react"
import { Trash2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Spinner } from "@/components/ui/spinner"
import type { ProjectResponse, UserPublicResponse } from "@/lib/api/client"
import { useAddMember, useChangeMemberRole, useProjectMembers, useRemoveMember } from "@/lib/api/queries"
import { canOwn, ROLE_LABEL, type ProjectRole } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { MemberPicker } from "./MemberPicker"

const ROLES: ProjectRole[] = ["viewer", "editor", "owner"]

function RoleSelect({
  value,
  onChange,
  ownerDisabled,
  "aria-label": ariaLabel,
}: {
  value: ProjectRole
  onChange: (role: ProjectRole) => void
  ownerDisabled: boolean
  "aria-label": string
}) {
  return (
    <Select value={value} onValueChange={(v) => v && onChange(v as ProjectRole)}>
      <SelectTrigger aria-label={ariaLabel} size="sm">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {ROLES.map((r) => (
          <SelectItem key={r} value={r} disabled={r === "owner" && ownerDisabled}>
            {ROLE_LABEL[r]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function MembersPanel({ project }: { project: ProjectResponse }) {
  const { sharing, user } = useAuth()
  const isOwner = canOwn(project.effective_role)
  const { data, isLoading } = useProjectMembers(project.id)
  const addMember = useAddMember(project.id)
  const changeRole = useChangeMemberRole(project.id)
  const removeMember = useRemoveMember(project.id)

  // A personal project has one member, its account, so it never grows an owner.
  const ownerDisabled = project.is_personal
  const [role, setRole] = useState<ProjectRole>("viewer")
  const [picked, setPicked] = useState<UserPublicResponse | null>(null)
  // Remounts the picker after a successful add, clearing its query/selection
  // rather than leaving a stale pick or search term behind.
  const [pickerKey, setPickerKey] = useState(0)

  const members = data?.data ?? []

  const addUser = (user: UserPublicResponse) => {
    addMember.mutate(
      { user_id: user.id, role },
      {
        onSuccess: () => {
          setPicked(null)
          setPickerKey((k) => k + 1)
        },
      },
    )
  }

  return (
    <div className="flex flex-col gap-4">
      {isOwner && (
        <div className="flex items-center gap-2">
          <RoleSelect value={role} onChange={setRole} ownerDisabled={ownerDisabled} aria-label="Role to add" />
          <MemberPicker
            key={pickerKey}
            projectId={project.id}
            disabled={addMember.isPending}
            onPick={sharing.memberLookup ? setPicked : addUser}
          />
          {sharing.memberLookup && (
            <Button
              type="button"
              disabled={!picked || addMember.isPending}
              onClick={() => picked && addUser(picked)}
            >
              Add
            </Button>
          )}
        </div>
      )}
      {isLoading ? (
        <Spinner className="py-4" />
      ) : (
        <ul className="flex flex-col gap-1">
          {members.map((m) => (
            <li key={m.user.id} className="flex items-center gap-3 rounded-md border px-3 py-2">
              <Avatar size="sm">
                <AvatarImage src={m.user.avatar_url ?? undefined} />
                <AvatarFallback className="text-xs">
                  {m.user.username.slice(0, 2).toUpperCase()}
                </AvatarFallback>
              </Avatar>
              <span className="flex-1 truncate text-sm font-medium">
                {m.user.username}
                {m.user.id === user?.id && (
                  <Badge variant="outline" className="ml-2">
                    You
                  </Badge>
                )}
              </span>
              {isOwner ? (
                <>
                  <RoleSelect
                    value={m.role}
                    onChange={(r) => changeRole.mutate({ userId: m.user.id, role: r })}
                    ownerDisabled={ownerDisabled}
                    aria-label={`Role for ${m.user.username}`}
                  />
                  <IconButton
                    label={`Remove ${m.user.username}`}
                    onClick={() => removeMember.mutate(m.user.id)}
                  >
                    <Trash2 className="size-4" />
                  </IconButton>
                </>
              ) : (
                <Badge variant="secondary">{ROLE_LABEL[m.role]}</Badge>
              )}
            </li>
          ))}
          {members.length === 0 && (
            <li className="py-4 text-center text-sm text-muted-foreground">No members yet.</li>
          )}
        </ul>
      )}
    </div>
  )
}
