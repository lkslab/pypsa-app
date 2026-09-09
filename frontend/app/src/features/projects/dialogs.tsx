/**
 * Project dialogs for create, edit, and delete. Deleting a registered project
 * (local mode) only unregisters it, since the directory belongs to the user.
 */
import { useCallback, useState, type FormEvent, type ReactNode } from "react"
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
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import type { ProjectResponse } from "@/lib/api/client"
import {
  projectFilterQ,
  useCreateProject,
  useDeleteProject,
  useNetworks,
  useProject,
  useProjectContents,
  useRegisterNetwork,
  useRegisterProject,
  useRuns,
  useUpdateProject,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** Server mode only needs a name, local mode clones into a user-chosen path, so this forks into two dialogs. */
export function NewProjectDialog({ open, onOpenChange }: DialogProps) {
  const { deploymentMode } = useAuth()
  return deploymentMode === "local" ? (
    <CloneProjectDialog open={open} onOpenChange={onOpenChange} />
  ) : (
    <ServerNewProjectDialog open={open} onOpenChange={onOpenChange} />
  )
}

function ServerNewProjectDialog({ open, onOpenChange }: DialogProps) {
  const [name, setName] = useState("")
  const [description, setDescription] = useState("")
  const create = useCreateProject()

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    create.mutate(
      { name: name.trim(), description: description.trim() || null, visibility: "private" },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create project</DialogTitle>
          <DialogDescription>
            A project groups networks, runs, reports and chats, and shares one visibility.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel htmlFor="project-name">Name</FieldLabel>
            <Input
              id="project-name"
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Nordics 2040"
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="project-description">Description</FieldLabel>
            <Textarea
              id="project-description"
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Grid study for the Nordics"
            />
          </Field>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!name.trim() || create.isPending}>
              {create.isPending && <Loader2 className="size-4 animate-spin" />}
              Create project
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/** The repo's own name from the URL, used as the clone's target directory. */
const repoName = (url: string) =>
  url.trim().replace(/\/+$/, "").split("/").pop()?.replace(/\.git$/, "") ?? ""

const joinPath = (dir: string, name: string) =>
  name ? `${dir.replace(/\/+$/, "")}/${name}` : dir

/** What a new project clones unless told otherwise: nearly every study starts from PyPSA-Eur. */
const DEFAULT_WORKFLOW = "https://github.com/PyPSA/pypsa-eur"

/** Clones a workflow into a directory and registers it. The suggested target (folder + repo name) stays editable. */
function CloneProjectDialog({ open, onOpenChange }: DialogProps) {
  const [dir, setDir] = useState<string>()
  // Null until edited directly, so the suggestion keeps tracking the picked folder and URL.
  const [edited, setEdited] = useState<string | null>(null)
  const [workflow, setWorkflow] = useState(DEFAULT_WORKFLOW)
  const [ref, setRef] = useState("")
  const register = useRegisterProject()

  const target = edited ?? (dir ? joinPath(dir, repoName(workflow)) : "")

  // Stable so the memoized FileChooser is shielded from keystrokes in the other fields.
  const pick = useCallback((folder: ChooserPick) => {
    setDir(folder.path)
    // Browsing elsewhere is a re-pick, so it takes the suggestion back over.
    setEdited(null)
  }, [])

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!target || !workflow.trim()) return
    // Clone runs long, so the dialog closes immediately and the tasks tool tracks progress.
    register.mutate({ path: target, workflow: workflow.trim(), ref: ref.trim() || null })
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="md:max-w-2xl h-[85vh] md:h-[80vh] flex flex-col">
        <DialogHeader>
          <DialogTitle>Create project</DialogTitle>
          <DialogDescription>
            Clone a workflow into a folder on this machine. The folder becomes the project.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col gap-4">
          <Field>
            <FieldLabel htmlFor="clone-workflow">Workflow repository</FieldLabel>
            <Input
              id="clone-workflow"
              autoFocus
              value={workflow}
              onChange={(e) => setWorkflow(e.target.value)}
              placeholder={DEFAULT_WORKFLOW}
            />
          </Field>
          <Field className="min-h-0 flex-1">
            <FieldLabel>Where to put it</FieldLabel>
            {/* Flex column so the chooser's list gets a bounded height and scrolls instead of spilling over the fields below. */}
            <div className="flex min-h-40 flex-1 flex-col overflow-hidden rounded-md border">
              <FileChooser select="dir" confirmLabel="Use this folder" onConfirm={pick} />
            </div>
          </Field>
          <Field>
            <FieldLabel htmlFor="clone-target">Target folder</FieldLabel>
            <Input
              id="clone-target"
              value={target}
              onChange={(e) => setEdited(e.target.value)}
              placeholder="/home/you/studies/pypsa-eur"
            />
            <FieldDescription>Must be empty or not exist yet.</FieldDescription>
          </Field>
          <Field>
            <FieldLabel htmlFor="clone-ref">Branch or tag</FieldLabel>
            <Input
              id="clone-ref"
              value={ref}
              onChange={(e) => setRef(e.target.value)}
              placeholder="Default branch"
            />
          </Field>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!target || !workflow.trim()}>
              Clone and register
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/**
 * Adopt a checkout or a `.nc` file that already exists. Registration is synchronous
 * and offline, so unlike a clone this waits for its answer before closing.
 */
export function OpenLocalDialog({ open, onOpenChange }: DialogProps) {
  const registerProject = useRegisterProject()
  const registerNetwork = useRegisterNetwork()
  const busy = registerProject.isPending || registerNetwork.isPending

  const confirm = (pick: ChooserPick) => {
    const close = () => onOpenChange(false)
    if (pick.kind === "dir") registerProject.mutate({ path: pick.path }, { onSuccess: close })
    else registerNetwork.mutate(pick.path, { onSuccess: close })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="md:max-w-2xl h-[85vh] md:h-[80vh] flex flex-col">
        <DialogHeader>
          <DialogTitle>Open</DialogTitle>
          <DialogDescription>
            Open a workflow checkout as a project, or a NetCDF file as a network. Nothing is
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
export function EditProjectDialog({ projectId, open, onOpenChange }: DialogProps & { projectId: string }) {
  const { data: project } = useProject(projectId)

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Project settings</DialogTitle>
        </DialogHeader>
        {project ? (
          <EditProjectForm project={project} onOpenChange={onOpenChange} />
        ) : (
          <Spinner className="py-8" />
        )}
      </DialogContent>
    </Dialog>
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
  // Local mode has no one to share with, so the visibility controls do not exist there.
  const canShare = useAuth().deploymentMode !== "local"
  const [form, setForm] = useState({
    name: project.name,
    description: project.description ?? "",
    isPublic: project.visibility === "public",
  })
  const set = (patch: Partial<typeof form>) => setForm({ ...form, ...patch })

  const publishing = canShare && form.isPublic && project.visibility !== "public"
  const exposed = usePrivateMembers(publishing ? project.id : undefined)
  // Reports and chats have no visibility of their own, so the project's reach is
  // the whole of theirs and a publish hands over every one of them.
  const { data: contents } = useProjectContents(publishing ? project.id : undefined)
  const alsoExposed = [
    countOf(contents?.reports.length ?? 0, "report"),
    countOf(contents?.sessions.length ?? 0, "chat"),
  ].filter(Boolean)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!form.name.trim()) return
    update.mutate(
      {
        name: form.name.trim(),
        description: form.description.trim() || null,
        visibility: form.isPublic ? "public" : "private",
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
          onChange={(e) => set({ name: e.target.value })}
        />
      </Field>
      <Field>
        <FieldLabel htmlFor="edit-project-description">Description</FieldLabel>
        <Textarea
          id="edit-project-description"
          rows={2}
          value={form.description}
          onChange={(e) => set({ description: e.target.value })}
        />
      </Field>
      {canShare && (
        <div className="flex items-center justify-between">
          <Label htmlFor="edit-project-public">Public project</Label>
          <Switch
            id="edit-project-public"
            checked={form.isPublic}
            onCheckedChange={(v) => set({ isPublic: v })}
          />
        </div>
      )}
      {publishing && (
        <div className="border border-warning/50 bg-warning/10 p-3 text-xs">
          <p className="font-medium">Everyone signed in to this server will be able to open it.</p>
          {exposed.length > 0 && (
            <>
              <p className="mt-1 text-muted-foreground">
                {exposed.length} private object{exposed.length === 1 ? "" : "s"} in this project
                become readable:
              </p>
              <ul className="mt-1 list-disc pl-4 text-muted-foreground">
                {exposed.map((m) => (
                  <li key={m.key}>{m.label}</li>
                ))}
              </ul>
            </>
          )}
          {alsoExposed.length > 0 && (
            <p className="mt-1 text-muted-foreground">
              The project&apos;s {alsoExposed.join(" and ")} become readable too, since they have no
              visibility of their own.
            </p>
          )}
        </div>
      )}
      <DialogFooter>
        <DialogClose render={<Button variant="outline" className="min-w-24" />}>
          Cancel
        </DialogClose>
        <Button type="submit" className="min-w-24" disabled={!form.name.trim() || update.isPending}>
          {update.isPending && <Loader2 className="size-4 animate-spin" />}
          Save
        </Button>
      </DialogFooter>
    </form>
  )
}

/** "2 reports", or nothing at all when there are none. */
const countOf = (n: number, noun: string) => (n ? `${n} ${noun}${n === 1 ? "" : "s"}` : "")

/**
 * The members a publish would expose. The contents endpoint carries only id and
 * name, so visibility comes from the list endpoints scoped to the project, which
 * is the one source that has it.
 */
function usePrivateMembers(projectId: string | undefined) {
  const { runsEnabled } = useAuth()
  const params = { limit: 100, filter_q: projectId ? projectFilterQ(projectId) : undefined }
  const networks = useNetworks(params, !!projectId)
  const runs = useRuns(params, !!projectId && runsEnabled)
  if (!projectId) return []
  return [
    ...(networks.data?.data ?? [])
      .filter((n) => n.visibility !== "public")
      .map((n) => ({ key: `network-${n.id}`, label: `Network ${n.name || n.filename}` })),
    ...(runs.data?.data ?? [])
      .filter((r) => r.visibility !== "public")
      .map((r) => ({ key: `run-${r.id}`, label: `Run ${r.workflow}` })),
  ]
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
