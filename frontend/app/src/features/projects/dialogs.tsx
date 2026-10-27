/**
 * Project dialogs for create, edit, and delete. Deleting a registered project
 * (local mode) only unregisters it, since the directory belongs to the user.
 */
import { useRef, useState, type FormEvent, type ReactNode } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ConfirmDialog, ConsequenceList } from "@/components/ConfirmDialog"
import { DialogBody } from "@/components/DialogBody"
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
  useDeleteProject,
  useProject,
  useProjectContents,
  useProjectNetworks,
  useOpenNetworkFile,
  useRegisterProject,
  useUpdateProject,
} from "@/lib/api/queries"
import { canOwn } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { MembersPanel } from "./MembersPanel"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * Adopt a checkout, or open a network file as a new project. Both are synchronous
 * and offline, so unlike a clone this waits for its answer before closing.
 */
export function OpenLocalDialog({ open, onOpenChange }: DialogProps) {
  const registerProject = useRegisterProject()
  const openFile = useOpenNetworkFile()
  const busy = registerProject.isPending || openFile.isPending

  const confirm = (pick: ChooserPick) => {
    const close = () => onOpenChange(false)
    if (pick.kind === "dir") registerProject.mutate({ path: pick.path }, { onSuccess: close })
    else openFile.mutate(pick.path, { onSuccess: close })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg" className="flex h-viewport-80 flex-col">
        <DialogHeader>
          <DialogTitle>Import project</DialogTitle>
          <DialogDescription>
            Pick a workflow checkout to import as a project, or a network file (.nc, .h5, .xlsx)
            to open as a new project. Nothing next to the original is copied or changed.
          </DialogDescription>
        </DialogHeader>
        <FileChooser
          select="any"
          confirmLabel="Import"
          busy={busy}
          onConfirm={confirm}
          footerStart={
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
          }
        />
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
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Project settings</DialogTitle>
          {project && !canOwn(project.effective_role) && (
            <DialogDescription>Only owners can change these settings.</DialogDescription>
          )}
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
  const update = useUpdateProject(project.id)
  // Held here so the footer below the tabs can gate Save on it.
  const [form, setForm] = useState<ProjectDraft>({
    name: project.name,
    description: project.description ?? "",
    instanceVisible: project.instance_visible,
  })

  // One footer below the tabs, so switching tabs never moves the actions. Members
  // apply as they are made, so that tab only needs a way out.
  return (
    <>
      <Tabs
        value={tab}
        onValueChange={(v) => setTab(v as "general" | "members")}
        className="flex min-h-0 flex-1 flex-col gap-4"
      >
        <div className="-mx-6 border-b px-6">
          <TabsList variant="line">
            <TabsTrigger value="general">General</TabsTrigger>
            <TabsTrigger value="members">Members</TabsTrigger>
          </TabsList>
        </div>
        <TabsContent value="general" className="flex min-h-0 flex-col">
          <DialogBody>
            <EditProjectForm
              project={project}
              form={form}
              setForm={setForm}
              update={update}
              onOpenChange={onOpenChange}
            />
          </DialogBody>
        </TabsContent>
        <TabsContent value="members" className="flex min-h-0 flex-col">
          <DialogBody>
            <MembersPanel project={project} />
          </DialogBody>
        </TabsContent>
      </Tabs>
      <DialogFooter>
        {tab === "general" ? (
          <>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>Cancel</DialogClose>
            <Button
              type="submit"
              form={EDIT_PROJECT_FORM}
              className="min-w-24"
              disabled={!canOwn(project.effective_role) || !form.name.trim() || update.isPending}
            >
              {update.isPending && <Loader2 className="size-4 animate-spin" />}
              Save
            </Button>
          </>
        ) : (
          <>
            {canOwn(project.effective_role) && (
              <span className="text-xs text-muted-foreground md:mr-auto">Changes apply immediately.</span>
            )}
            <DialogClose render={<Button className="min-w-24" />}>Done</DialogClose>
          </>
        )}
      </DialogFooter>
    </>
  )
}

const EDIT_PROJECT_FORM = "edit-project-form"

type ProjectDraft = { name: string; description: string; instanceVisible: boolean }

function EditProjectForm({
  project,
  form,
  setForm,
  update,
  onOpenChange,
}: {
  project: ProjectResponse
  form: ProjectDraft
  setForm: (form: ProjectDraft) => void
  update: ReturnType<typeof useUpdateProject>
  onOpenChange: (open: boolean) => void
}) {
  const isOwner = canOwn(project.effective_role)
  // The instance-visible switch only exists when sharing is on for the
  // instance — local mode and a server with it off both answer false.
  const canShare = useAuth().sharing.instanceVisible
  const set = (patch: Partial<ProjectDraft>) => setForm({ ...form, ...patch })
  // Selects the name field's text once, on the dialog's own opening focus, so
  // typing replaces it. A later re-focus (tabbing away and back) must not
  // re-select, or a stray keystroke there would wipe the whole field.
  const selectedOnce = useRef(false)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (isOwner && !form.name.trim()) return
    // An unchanged name is not sent: the server clears `name_is_default` on
    // any name it receives, and a project still waiting for its generated
    // name would otherwise keep "Untitled project N" over a description edit.
    const name = form.name.trim()
    update.mutate(
      {
        ...(isOwner && name !== project.name ? { name } : {}),
        description: form.description.trim() || null,
        instance_visible: form.instanceVisible,
      },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <form id={EDIT_PROJECT_FORM} onSubmit={submit} className="flex flex-col gap-4">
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
        <FieldLabel htmlFor="edit-project-description">
          Description <span className="font-normal text-muted-foreground">(optional)</span>
        </FieldLabel>
        <Textarea
          id="edit-project-description"
          rows={2}
          value={form.description}
          disabled={!isOwner}
          onChange={(e) => set({ description: e.target.value })}
        />
      </Field>
      {canShare && (
        <div className="flex items-start justify-between gap-4 pt-1">
          <div className="flex flex-col gap-0.5">
            <Label htmlFor="edit-project-visible">Visible to everyone</Label>
            <span className="text-xs text-muted-foreground">
              Anyone on this instance can view it. Only members can edit.
            </span>
          </div>
          <Switch
            id="edit-project-visible"
            checked={form.instanceVisible}
            disabled={!isOwner}
            onCheckedChange={(v) => set({ instanceVisible: v })}
          />
        </div>
      )}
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
  const { data: networks } = useProjectNetworks(projectId)
  const remove = useDeleteProject()

  const groups = [
    { label: "network", items: (networks?.data ?? []).map((n) => n.name) },
        { label: "run", items: (contents?.runs ?? []).map((r) => r.workflow) },
    { label: "report", items: (contents?.reports ?? []).map((r) => r.name) },
    { label: "chat", items: (contents?.sessions ?? []).map((s) => s.name) },
  ].filter((g) => g.items.length > 0)

  // A registered project's directory is the user's, so deleting it only unregisters rather than destroys.
  const registered = !!project?.path
  const name = project?.name ?? "This project"

  const description: ReactNode = registered ? (
    <>
      “{name}” will be unregistered. {project?.path} stays on disk exactly as it is, and nothing
      inside it is deleted.
      {/* Clarifies where the listed rows went, so the list isn't read as a threat to the files. */}
      {groups.length > 0 && " These are removed from the app, whatever they point at stays."}
    </>
  ) : (
    <>“{name}” and everything in it will be permanently deleted.</>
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
      size="md"
    >
      {groups.length > 0 && <ConsequenceList groups={groups} />}
    </ConfirmDialog>
  )
}
