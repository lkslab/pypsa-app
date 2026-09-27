/**
 * Project dialogs for create, edit, and delete. Deleting a registered project
 * (local mode) only unregisters it, since the directory belongs to the user.
 */
import { useRef, useState, type FormEvent, type ReactNode } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ConfirmDialog } from "@/components/ConfirmDialog"
import { FileChooser, type ChooserPick } from "./FileChooser"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import type { ProjectResponse } from "@/lib/api/client"
import {
  useCreateProject,
  useDeleteProject,
  useProject,
  useProjectContents,
  useRegisterNetwork,
  useRegisterProject,
  useUpdateProject,
} from "@/lib/api/queries"
import { canOwn } from "@/lib/roles"
import { stemOf } from "@/lib/stem"
import { useAuth } from "@/stores/auth"
import { MembersPanel } from "./MembersPanel"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** A path's basename, stemmed the same way the backend names a single-file
 *  registration's project. */
function fileStem(path: string): string | undefined {
  const base = path.replace(/\/+$/, "").split("/").pop() ?? ""
  return stemOf(base)
}

/**
 * Adopt a checkout or a `.nc` file that already exists. Registration is synchronous
 * and offline, so unlike a clone this waits for its answer before closing.
 */
export function OpenLocalDialog({ open, onOpenChange }: DialogProps) {
  const createProject = useCreateProject()
  const registerProject = useRegisterProject()
  const registerNetwork = useRegisterNetwork()
  const busy = createProject.isPending || registerProject.isPending || registerNetwork.isPending
  // A retry after a failed register (the dialog stays open, since `close`
  // only fires on that call's own success) must not make a second project.
  // Once a picked file's own create succeeds, its path and id are kept here
  // and the id reused rather than asking createProject again. Keyed by path,
  // not a single slot, so switching to a different file and back still finds
  // the first file's project instead of orphaning it and filing a duplicate.
  const createdProjects = useRef<Map<string, string>>(new Map())

  const confirm = (pick: ChooserPick) => {
    const close = () => onOpenChange(false)
    if (pick.kind === "dir") {
      registerProject.mutate({ path: pick.path }, { onSuccess: close })
      return
    }
    const existingId = createdProjects.current.get(pick.path)
    if (existingId) {
      registerNetwork.mutate({ path: pick.path, projectId: existingId }, { onSuccess: close })
      return
    }
    // A picked file has no project of its own yet, so create one named after
    // its own stem, mirroring the backend's single-file registration, then
    // register the file into it.
    createProject.mutate(
      { name: fileStem(pick.path) },
      {
        onSuccess: (project) => {
          createdProjects.current.set(pick.path, project.id)
          registerNetwork.mutate({ path: pick.path, projectId: project.id }, { onSuccess: close })
        },
      },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="md:max-w-2xl h-viewport-85 md:h-viewport-80 flex flex-col">
        <DialogHeader>
          <DialogTitle>Import project</DialogTitle>
          <DialogDescription>
            Import a workflow checkout as a project, or a NetCDF file as a network. Nothing is
            copied or changed.
          </DialogDescription>
        </DialogHeader>
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-md border">
          <FileChooser
            select="any"
            confirmLabel="Open"
            busy={busy}
            onConfirm={confirm}
            footerStart={
              <DialogClose render={<Button variant="outline" size="sm" className="min-w-24" />}>
                Cancel
              </DialogClose>
            }
          />
        </div>
      </DialogContent>
    </Dialog>
  )
}

/**
 * The shell mounts the form only once the project is there, so an edit made
 * while it was still loading cannot freeze empty values into the draft.
 */
export function EditProjectDialog({
  projectId,
  tab,
  open,
  onOpenChange,
}: DialogProps & { projectId: string; tab?: "general" | "members" }) {
  const { data: project } = useProject(projectId)

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="md:max-w-lg">
        <DialogHeader>
          <DialogTitle>Project settings</DialogTitle>
        </DialogHeader>
        {project ? (
          <EditProjectTabs project={project} initialTab={tab} onOpenChange={onOpenChange} />
        ) : (
          <Spinner className="py-8" />
        )}
      </DialogContent>
    </Dialog>
  )
}

function EditProjectTabs({
  project,
  initialTab,
  onOpenChange,
}: {
  project: ProjectResponse
  initialTab?: "general" | "members"
  onOpenChange: (open: boolean) => void
}) {
  // A non-owner has nothing to do on General (every field there is disabled),
  // so the dialog opens straight on Members unless the request named a tab.
  const [tab, setTab] = useState(initialTab ?? (canOwn(project.effective_role) ? "general" : "members"))

  return (
    <Tabs value={tab} onValueChange={(v) => setTab(v as "general" | "members")}>
      <TabsList className="grid w-full grid-cols-2">
        <TabsTrigger value="general">General</TabsTrigger>
        <TabsTrigger value="members">Members</TabsTrigger>
      </TabsList>
      <TabsContent value="general" className="mt-4">
        <EditProjectForm project={project} onOpenChange={onOpenChange} />
      </TabsContent>
      <TabsContent value="members" className="mt-4">
        <MembersPanel project={project} />
      </TabsContent>
    </Tabs>
  )
}

function EditProjectForm({
  project,
  onOpenChange,
}: {
  project: ProjectResponse
  onOpenChange: (open: boolean) => void
}) {
  const update = useUpdateProject(project.id)
  const isOwner = canOwn(project.effective_role)
  // The instance-visible switch only exists when sharing is on for the
  // instance — local mode and a server with it off both answer false.
  const canShare = useAuth().sharing.instanceVisible
  const [form, setForm] = useState({
    name: project.name,
    description: project.description ?? "",
    instanceVisible: project.instance_visible,
  })
  const set = (patch: Partial<typeof form>) => setForm({ ...form, ...patch })
  // Selects the name field's text once, on the dialog's own opening focus, so
  // typing replaces it. A later re-focus (tabbing away and back) must not
  // re-select, or a stray keystroke there would wipe the whole field.
  const selectedOnce = useRef(false)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (isOwner && !form.name.trim()) return
    update.mutate(
      {
        ...(isOwner ? { name: form.name.trim() } : {}),
        description: form.description.trim() || null,
        instance_visible: form.instanceVisible,
      },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <Field>
        <FieldLabel htmlFor="edit-project-name">Name</FieldLabel>
        <Input
          id="edit-project-name"
          autoFocus
          value={form.name}
          disabled={!isOwner}
          onChange={(e) => set({ name: e.target.value })}
          onFocus={(e) => {
            if (selectedOnce.current) return
            selectedOnce.current = true
            e.target.select()
          }}
        />
      </Field>
      <Field>
        <FieldLabel htmlFor="edit-project-description">Description</FieldLabel>
        <Textarea
          id="edit-project-description"
          rows={2}
          value={form.description}
          disabled={!isOwner}
          onChange={(e) => set({ description: e.target.value })}
        />
      </Field>
      {canShare && (
        <div className="flex items-center justify-between">
          <Label htmlFor="edit-project-visible">Visible to everyone on this instance</Label>
          <Switch
            id="edit-project-visible"
            checked={form.instanceVisible}
            disabled={!isOwner}
            onCheckedChange={(v) => set({ instanceVisible: v })}
          />
        </div>
      )}
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>
          Cancel
        </DialogClose>
        <Button
          type="submit"
          className="min-w-24"
          disabled={!isOwner || !form.name.trim() || update.isPending}
        >
          {update.isPending && <Loader2 className="size-4 animate-spin" />}
          Save
        </Button>
      </DialogFooter>
    </form>
  )
}

export function DeleteProjectDialog({
  projectId,
  onOpenChange,
}: {
  projectId: string
  onOpenChange: (open: boolean) => void
}) {
  const { data: project } = useProject(projectId)
  const { data: contents } = useProjectContents(projectId)
  const remove = useDeleteProject()

  const groups: { label: string; items: string[] }[] = [
    { label: "networks", items: (contents?.networks ?? []).map((n) => n.name || n.id) },
    { label: "runs", items: (contents?.runs ?? []).map((r) => r.workflow) },
    { label: "reports", items: (contents?.reports ?? []).map((r) => r.name) },
    { label: "chats", items: (contents?.sessions ?? []).map((s) => s.name) },
  ].filter((g) => g.items.length > 0)

  // A registered project's directory is the user's, so deleting it only unregisters rather than destroys.
  const registered = !!project?.path

  const description: ReactNode = (
    <>
      <span className="block">
        {registered ? (
          <>
            “{project?.name ?? "This project"}” will be unregistered. {project?.path} stays on disk
            exactly as it is, and nothing inside it is deleted.
          </>
        ) : (
          <>“{project?.name ?? "This project"}” and everything in it will be permanently deleted.</>
        )}
      </span>
      {/* Clarifies where these rows went, so the list isn't read as a threat to the files. */}
      {registered && groups.length > 0 && (
        <span className="mt-1 block">
          These are removed from the app; whatever they point at in the folder stays.
        </span>
      )}
      {groups.map((g) => (
        <span key={g.label} className="mt-1 block">
          <span className="font-medium">
            {g.items.length} {g.label}:
          </span>{" "}
          {g.items.join(", ")}
        </span>
      ))}
    </>
  )

  return (
    <ConfirmDialog
      title={registered ? "Unregister project?" : "Delete project?"}
      description={description}
      confirmLabel={registered ? "Unregister project" : "Delete project"}
      cancelLabel="Keep project"
      // The name has to be typed out, because this takes more than the project.
      confirmPhrase={project?.name}
      // No project yet means no phrase to type, which would leave the gate open.
      disabled={!project}
      onConfirm={() =>
        remove
          .mutateAsync(projectId)
          .then(() => onOpenChange(false))
          .catch(() => {})
      }
      onOpenChange={onOpenChange}
    />
  )
}
