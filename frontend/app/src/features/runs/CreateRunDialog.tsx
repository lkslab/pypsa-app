import { useState } from "react"
import { ChevronRight, Loader2 } from "lucide-react"
import { toast } from "sonner"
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
import { EMPTY_RUN_FORM, toRunCreate, type RunForm } from "./run-form"

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function CreateRunDialog({ open, onOpenChange }: Props) {
  const { data: backends } = useUserBackends({ enabled: open })

  const [form, setForm] = useState<RunForm>(EMPTY_RUN_FORM)
  const createRun = useCreateRun()
  const busy = createRun.isPending

  const set = <K extends keyof RunForm>(key: K, value: RunForm[K]) =>
    setForm((f) => ({ ...f, [key]: value }))

  /**
   * Every text field is the same three props, so spread them rather than repeat
   * them. The id ties the field to its <Label>, which is what lets a screen
   * reader announce what is being asked for.
   */
  const text = (key: Exclude<keyof RunForm, "isPublic">) => ({
    id: `run-${key}`,
    value: form[key],
    onChange: (e: { target: { value: string } }) => set(key, e.target.value),
  })

  const activeBackends = backends?.filter((b) => b.is_active) ?? []

  const submit = () => {
    const result = toRunCreate(form)
    if (!result.ok) {
      toast.error(result.error)
      return
    }
    // The hook invalidates the list and opens the new run's tab on success.
    createRun.mutate(result.body, { onSuccess: () => onOpenChange(false) })
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New run</DialogTitle>
          <DialogDescription>Launch a Snakemake workflow on a Snakedispatch backend.</DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="run-workflow">Workflow repository *</Label>
            <Input placeholder="https://github.com/org/workflow.git" {...text("workflow")} />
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

          <Collapsible>
            <CollapsibleTrigger className="group flex items-center gap-1 text-sm font-medium text-muted-foreground hover:text-foreground">
              <ChevronRight className="size-4 transition-transform group-data-panel-open:rotate-90" />
              Advanced
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-3 flex flex-col gap-3">
              <div className="grid gap-1.5">
                <Label htmlFor="run-envVars">Environment variables (KEY=value per line)</Label>
                <Textarea rows={3} className="font-mono text-xs" {...text("envVars")} />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="run-importNetworks">Import networks after run (paths, one per line)</Label>
                <Textarea
                  rows={2}
                  className="font-mono text-xs"
                  placeholder="results/networks/solved.nc"
                  {...text("importNetworks")}
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div className="grid gap-1.5">
                  <Label htmlFor="run-cacheKey">Cache key</Label>
                  <Input {...text("cacheKey")} />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="run-cacheDirs">Cache dirs (one per line)</Label>
                  <Textarea
                    rows={2}
                    className="font-mono text-xs"
                    placeholder="./data"
                    {...text("cacheDirs")}
                  />
                </div>
              </div>
            </CollapsibleContent>
          </Collapsible>
        </div>

        <DialogFooter>
          <Button onClick={submit} disabled={busy}>
            {busy && <Loader2 className="size-4 animate-spin" />}
            Launch run
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
