import { useEffect, useRef, useState, type FormEvent } from "react"
import { ChevronRight, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Combobox } from "@/components/ui/combobox"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useCreateRun, useUserBackends } from "@/lib/api/queries"
import { useOwnProjects } from "@/features/projects/AssignProjectMenu"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { cn } from "@/lib/utils"
import { EMPTY_RUN_FORM, toRunCreate, type RunForm, type RunFormField } from "./run-form"
import { requestRunNotifications } from "./use-run-notices"

interface Props {
  open: boolean
  /** Prefilled fields, for re-running an existing run. */
  initial?: RunForm
  onOpenChange: (open: boolean) => void
}

/** Fields that live inside the collapsed Advanced section. */
const ADVANCED_FIELDS: RunFormField[] = ["envVars"]

export function CreateRunDialog({ open, initial, onOpenChange }: Props) {
  const { data: backends, isLoading: backendsLoading } = useUserBackends({ enabled: open })
  const projects = useOwnProjects()
  const currentProjectId = useWorkspaceLayout((s) => s.currentProjectId)

  const [form, setForm] = useState<RunForm>(
    initial ?? { ...EMPTY_RUN_FORM, projectId: currentProjectId },
  )
  const [error, setError] = useState<{ field: RunFormField; message: string } | null>(null)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const formRef = useRef<HTMLFormElement>(null)
  const projectFieldRef = useRef<HTMLDivElement>(null)
  const createRun = useCreateRun()
  const busy = createRun.isPending

  // Combobox has no autoFocus prop of its own, so the trigger button it
  // renders is focused directly once the dialog has mounted.
  useEffect(() => {
    if (open) projectFieldRef.current?.querySelector<HTMLButtonElement>("button")?.focus()
  }, [open])

  // The project pins the workflow on its first run, so an already-pinned URL is
  // shown read-only and the workflow is sent only while the project is unpinned.
  const project = projects.find((p) => p.id === form.projectId)
  const pinnedWorkflow = project?.workflow_url ?? null

  const set = <K extends keyof RunForm>(key: K, value: RunForm[K]) => {
    setForm((f) => ({ ...f, [key]: value }))
    // Clearing on edit keeps the message tied to what is still wrong.
    setError((e) => (e?.field === key ? null : e))
  }

  /**
   * Every text field is the same three props, so spread them rather than repeat
   * them. The id ties the field to its <Label>, which is what lets a screen
   * reader announce what is being asked for.
   */
  const text = (key: Exclude<keyof RunForm, "isPublic">) => ({
    id: `run-${key}`,
    value: form[key],
    "aria-invalid": error?.field === key || undefined,
    onChange: (e: { target: { value: string } }) => set(key, e.target.value),
  })

  /** The message under the field it belongs to, rather than in a corner toast. */
  const fieldError = (key: RunFormField) =>
    error?.field === key ? <FieldError>{error.message}</FieldError> : null

  const activeBackends = backends?.filter((b) => b.is_active) ?? []
  const noBackends = !backendsLoading && activeBackends.length === 0

  const submit = (e?: FormEvent) => {
    e?.preventDefault()
    const result = toRunCreate(form, pinnedWorkflow)
    if (!result.ok) {
      setError({ field: result.field, message: result.error })
      // A message about a field nobody can see is not a message.
      if (ADVANCED_FIELDS.includes(result.field)) setAdvancedOpen(true)
      requestAnimationFrame(() =>
        formRef.current?.querySelector<HTMLElement>(`#run-${result.field}`)?.focus(),
      )
      return
    }
    setError(null)
    // Launching something that runs for hours is the moment where asking to be
    // notified makes sense to the user.
    requestRunNotifications()
    // The hook invalidates the list and opens the new run's tab on success.
    createRun.mutate(
      { body: result.body, workflow: result.workflow },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="max-h-[85vh] overflow-y-auto md:max-w-lg">
        <DialogHeader>
          <DialogTitle>{initial ? "Run again" : "Launch run"}</DialogTitle>
          <DialogDescription>
            Run a workflow — a reproducible pipeline defined in a git repository — on a compute
            backend.
          </DialogDescription>
        </DialogHeader>

        <form ref={formRef} onSubmit={submit} className="flex flex-col gap-3">
          {noBackends && (
            <div className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">
              No compute backend is available to you. Ask an administrator to configure one before
              launching a run.
            </div>
          )}
          {initial && (
            <p className="text-xs text-muted-foreground">
              Settings copied from the earlier run. Environment variables are not carried over.
            </p>
          )}
          <Field>
            <FieldLabel>Project *</FieldLabel>
            <div ref={projectFieldRef}>
              <Combobox
                options={projects.map((p) => ({ value: p.id, label: p.name }))}
                value={form.projectId || null}
                onSelect={(v) => set("projectId", v)}
                placeholder="Project"
                emptyText="No projects yet."
                aria-label="Project"
              />
            </div>
            {fieldError("projectId")}
          </Field>
          {pinnedWorkflow ? (
            <Field>
              <FieldLabel htmlFor="run-workflow">Workflow repository</FieldLabel>
              <Input id="run-workflow" value={pinnedWorkflow} readOnly disabled />
            </Field>
          ) : (
            <Field>
              <FieldLabel htmlFor="run-workflow">Workflow repository *</FieldLabel>
              <Input placeholder="https://github.com/org/workflow.git" {...text("workflow")} />
              {fieldError("workflow")}
            </Field>
          )}
          <Field>
            <FieldLabel htmlFor="run-configfile">Config file</FieldLabel>
            <Input placeholder="config/config.yaml" {...text("configfile")} />
          </Field>
          {activeBackends.length === 1 && (
            <p className="text-xs text-muted-foreground">Runs on {activeBackends[0].name}.</p>
          )}
          {activeBackends.length > 1 && (
            <Field>
              <FieldLabel htmlFor="run-backend">Backend</FieldLabel>
              <Select
                value={form.backendId}
                onValueChange={(v) => v && set("backendId", v)}
                // Without items the trigger shows the backend id instead of its name.
                items={activeBackends.map((b) => ({ value: b.id, label: b.name }))}
              >
                <SelectTrigger id="run-backend">
                  <SelectValue placeholder="Backend" />
                </SelectTrigger>
                <SelectContent>
                  {activeBackends.map((b) => (
                    <SelectItem key={b.id} value={b.id}>
                      {b.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          )}
          <Field>
            <FieldLabel htmlFor="run-snakemakeArgs">Snakemake arguments</FieldLabel>
            <Input placeholder="--until solve_all_networks" {...text("snakemakeArgs")} />
          </Field>
          <div className="flex items-center justify-between">
            <Label htmlFor="run-public">Public run</Label>
            <Switch
              id="run-public"
              checked={form.isPublic}
              onCheckedChange={(v) => set("isPublic", v)}
            />
          </div>

          <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen}>
            <CollapsibleTrigger className="group flex items-center gap-1 text-sm font-medium text-muted-foreground hover:text-foreground">
              <ChevronRight
                className={cn("size-4 transition-transform", advancedOpen && "rotate-90")}
              />
              Advanced
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-3 flex flex-col gap-3">
              <Field>
                <FieldLabel htmlFor="run-envVars">Environment variables (KEY=value per line)</FieldLabel>
                <Textarea rows={3} className="font-mono text-xs" {...text("envVars")} />
                {fieldError("envVars")}
              </Field>
            </CollapsibleContent>
          </Collapsible>

          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" disabled={busy} />}>
              Cancel
            </DialogClose>
            <Button
              type="submit"
              className="min-w-24"
              disabled={busy || noBackends || !form.projectId}
            >
              {busy && <Loader2 className="size-4 animate-spin" />}
              Launch run
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
