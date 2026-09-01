/**
 * The project dialogs. A project owns its contents, so both the edit and the
 * delete read the contents endpoint first. Publishing a project publishes what is
 * inside it, and deleting one destroys it — unless the project is a registered
 * directory, which is the user's and only gets forgotten.
 *
 * In local mode a project is a directory on this machine, so creating one means
 * cloning a workflow into a path and "Open folder" adopts a checkout that exists
 * already. Both go through the register endpoint, which only local mode mounts.
 */
import { useState, type FormEvent, type ReactNode } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ConfirmDialog } from "@/components/ConfirmDialog"
import { DirectoryPicker } from "@/features/projects/DirectoryPicker"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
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
  useRegisterProject,
  useRuns,
  useUpdateProject,
} from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"

interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * Creating a project means two different things in the two modes. On a server the
 * app owns the workdir and provisions it, so a name is all there is to say. Locally
 * the project is a directory of the user's, so the create is a clone into a path
 * they choose — which is why this is a fork rather than an extra field.
 */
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
          <DialogTitle>New project</DialogTitle>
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
              placeholder="What this project is for"
            />
          </Field>
          <DialogFooter>
            <Button type="submit" disabled={!name.trim() || create.isPending}>
              {create.isPending && <Loader2 className="size-4 animate-spin" />}
              Create project
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/** The directory a clone of this URL would land in: the repo's own name. */
const repoName = (url: string) =>
  url.trim().replace(/\/+$/, "").split("/").pop()?.replace(/\.git$/, "") ?? ""

const joinPath = (dir: string, name: string) =>
  name ? `${dir.replace(/\/+$/, "")}/${name}` : dir

/**
 * Clone a workflow into a directory and register it, the local-mode create. The
 * target is suggested from the browsed folder and the repo's name and stays
 * editable, so the common case is two clicks and the unusual one is still typable.
 */
function CloneProjectDialog({ open, onOpenChange }: DialogProps) {
  const [dir, setDir] = useState<string>()
  // null until the user types: the suggestion keeps following the picker and the
  // URL until they take the path over.
  const [edited, setEdited] = useState<string | null>(null)
  const [workflow, setWorkflow] = useState("")
  const [ref, setRef] = useState("")
  const register = useRegisterProject()

  const target = edited ?? (dir ? joinPath(dir, repoName(workflow)) : "")

  const pick = (path: string) => {
    setDir(path)
    // Browsing elsewhere is a re-pick, so it takes the suggestion back over.
    setEdited(null)
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!target || !workflow.trim()) return
    // A clone runs for as long as the repo takes, so the dialog gets out of the
    // way and the tasks tool carries it, the same as a network import.
    register.mutate({ path: target, workflow: workflow.trim(), ref: ref.trim() || null })
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New project</DialogTitle>
          <DialogDescription>
            Clone a workflow into a folder on this machine. The folder becomes the project.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel htmlFor="clone-workflow">Workflow repository</FieldLabel>
            <Input
              id="clone-workflow"
              autoFocus
              value={workflow}
              onChange={(e) => setWorkflow(e.target.value)}
              placeholder="https://github.com/PyPSA/pypsa-eur"
            />
          </Field>
          <Field>
            <FieldLabel>Where to put it</FieldLabel>
            <DirectoryPicker mode="dir" value={dir} onChange={pick} />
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
            <Button type="submit" disabled={!target || !workflow.trim()}>
              Clone and register
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/**
 * Adopt a checkout that already exists. Registration is synchronous and offline,
 * so unlike the clone this one waits for its answer and reports it in place.
 */
export function OpenFolderDialog({ open, onOpenChange }: DialogProps) {
  const [path, setPath] = useState<string>()
  const register = useRegisterProject()

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!path) return
    register.mutate({ path }, { onSuccess: () => onOpenChange(false) })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Open folder</DialogTitle>
          <DialogDescription>
            Register a workflow checkout on this machine as a project. Nothing is copied and
            nothing in it is changed.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <Field>
            <FieldLabel>Folder</FieldLabel>
            <DirectoryPicker mode="dir" value={path} onChange={setPath} />
            <FieldDescription>Open the folder you want; it has to be a git checkout.</FieldDescription>
          </Field>
          <DialogFooter>
            <Button type="submit" disabled={!path || register.isPending}>
              {register.isPending && <Loader2 className="size-4 animate-spin" />}
              Register folder
            </Button>
          </DialogFooter>
        </form>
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
          <div className="flex justify-center py-8">
            <Loader2 className="size-4 animate-spin text-muted-foreground" />
          </div>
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
  const [form, setForm] = useState({
    name: project.name,
    description: project.description ?? "",
    isPublic: project.visibility === "public",
  })
  const set = (patch: Partial<typeof form>) => setForm({ ...form, ...patch })

  const publishing = form.isPublic && project.visibility !== "public"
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
      <div className="flex items-center justify-between">
        <Label htmlFor="edit-project-public">Public project</Label>
        <Switch
          id="edit-project-public"
          checked={form.isPublic}
          onCheckedChange={(v) => set({ isPublic: v })}
        />
      </div>
      {publishing && (
        <div className="border border-amber-500/50 bg-amber-500/10 p-3 text-xs">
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
        <Button type="submit" disabled={!form.name.trim() || update.isPending}>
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

  // A registered project's directory is the user's. Deleting one gives it up
  // rather than destroying it, so it says so instead of threatening the files.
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
      {/* The rows below go either way, so an unregister says where they went and
          the list underneath is not read as a threat to the files. */}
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
      // The name has to be typed out, because this takes more than the project.
      confirmPhrase={project?.name}
      // No project yet means no phrase to type, which would leave the gate open.
      busy={remove.isPending || !project}
      onConfirm={() => remove.mutate(projectId, { onSuccess: () => onOpenChange(false) })}
      onOpenChange={onOpenChange}
    />
  )
}
