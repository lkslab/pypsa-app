import { useRef, useState, type FormEvent } from "react"
import { ChevronRight, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useCreateRun, useUserBackends } from "@/lib/api/queries"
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
const ADVANCED_FIELDS: RunFormField[] = ["envVars", "importNetworks", "cacheKey", "cacheDirs"]

export function CreateRunDialog({ open, initial, onOpenChange }: Props) {
  const { data: backends, isLoading: backendsLoading } = useUserBackends({ enabled: open })

  const [form, setForm] = useState<RunForm>(initial ?? EMPTY_RUN_FORM)
  const [error, setError] = useState<{ field: RunFormField; message: string } | null>(null)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const formRef = useRef<HTMLFormElement>(null)
  const createRun = useCreateRun()
  const busy = createRun.isPending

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
    error?.field === key ? (
      <p role="alert" className="text-xs text-destructive">
        {error.message}
      </p>
    ) : null

  const activeBackends = backends?.filter((b) => b.is_active) ?? []
  const noBackends = !backendsLoading && activeBackends.length === 0

  const submit = (e?: FormEvent) => {
    e?.preventDefault()
    const result = toRunCreate(form)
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
    createRun.mutate(result.body, { onSuccess: () => onOpenChange(false) })
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{initial ? "Run again" : "New run"}</DialogTitle>
          <DialogDescription>
            Run a Snakemake workflow — a reproducible pipeline defined in a git repository — on a
            compute backend.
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
          <div className="grid gap-1.5">
            <Label htmlFor="run-workflow">Workflow repository *</Label>
            <Input placeholder="https://github.com/org/workflow.git" {...text("workflow")} />
            {fieldError("workflow")}
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="run-gitRef">Git ref</Label>
              <Input placeholder="main" {...text("gitRef")} />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="run-configfile">Config file</Label>
              <Input placeholder="config/config.yaml" {...text("configfile")} />
            </div>
          </div>
          {activeBackends.length === 1 && (
            <p className="text-xs text-muted-foreground">Runs on {activeBackends[0].name}.</p>
          )}
          {activeBackends.length > 1 && (
            <div className="grid gap-1.5">
              <Label>Backend</Label>
              <Select
                value={form.backendId}
                onValueChange={(v) => v && set("backendId", v)}
                // Without items the trigger shows the backend id instead of its name.
                items={activeBackends.map((b) => ({ value: b.id, label: b.name }))}
              >
                <SelectTrigger>
                  <SelectValue placeholder="Select backend" />
                </SelectTrigger>
                <SelectContent>
                  {activeBackends.map((b) => (
                    <SelectItem key={b.id} value={b.id}>
                      {b.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          <div className="grid gap-1.5">
            <Label htmlFor="run-snakemakeArgs">Snakemake arguments</Label>
            <Input placeholder="--until solve_all_networks" {...text("snakemakeArgs")} />
          </div>
          <div className="flex items-center justify-between">
            <Label htmlFor="run-public">Public run</Label>
            <Switch
              id="run-public"
              checked={form.isPublic}
              onCheckedChange={(v) => set("isPublic", v)}
            />
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="run-importNetworks">Import networks after run (paths, one per line)</Label>
            <Textarea
              rows={2}
              className="font-mono text-xs"
              placeholder="results/networks/solved.nc"
              {...text("importNetworks")}
            />
            <p className="text-xs text-muted-foreground">
              Networks written to these paths are imported when the run finishes.
            </p>
          </div>

          <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen}>
            <CollapsibleTrigger className="group flex items-center gap-1 text-sm font-medium text-muted-foreground hover:text-foreground">
              <ChevronRight
                className={cn("size-4 transition-transform", advancedOpen && "rotate-90")}
              />
              Advanced
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-3 flex flex-col gap-3">
              <div className="grid gap-1.5">
                <Label htmlFor="run-envVars">Environment variables (KEY=value per line)</Label>
                <Textarea rows={3} className="font-mono text-xs" {...text("envVars")} />
                {fieldError("envVars")}
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div className="grid gap-1.5">
                  <Label htmlFor="run-cacheKey">Cache key</Label>
                  <Input {...text("cacheKey")} />
                  {fieldError("cacheKey")}
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="run-cacheDirs">Cache dirs (one per line)</Label>
                  <Textarea
                    rows={2}
                    className="font-mono text-xs"
                    placeholder="./data"
                    {...text("cacheDirs")}
                  />
                  {fieldError("cacheDirs")}
                </div>
              </div>
            </CollapsibleContent>
          </Collapsible>

          <DialogFooter>
            <Button type="submit" disabled={busy || noBackends}>
              {busy && <Loader2 className="size-4 animate-spin" />}
              Launch run
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
