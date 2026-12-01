/** The create/edit dialog for one trigger. */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { ApiError, type Trigger, type TriggerIn } from "@/lib/api/client"
import { useCreateTrigger, useUpdateTrigger } from "@/lib/api/queries"
import { numberOrNull } from "@/lib/utils"

interface TriggerDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The trigger being edited, or `null` for a new one. */
  trigger: Trigger | null
}

const UNTIL_ITEMS = [
  { value: "bundle", label: "bundle" },
  { value: "results", label: "results" },
]

const KIND_ITEMS = [
  { value: "schedule", label: "schedule" },
  { value: "pr", label: "pr" },
]

export function TriggerDialog({ open, onOpenChange, trigger }: TriggerDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{trigger ? "Edit trigger" : "New trigger"}</DialogTitle>
          <DialogDescription>
            A batch of evals against dev, on a schedule or against a PR head. Leave a filter empty to run everything.
          </DialogDescription>
        </DialogHeader>
        {open && <TriggerForm trigger={trigger} onOpenChange={onOpenChange} />}
      </DialogContent>
    </Dialog>
  )
}

function Field({ label, htmlFor, children }: { label: string; htmlFor?: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-sm font-medium" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
    </div>
  )
}

/** Empty text means unset. */
const orNull = (text: string) => text.trim() || null

function TriggerForm({ trigger, onOpenChange }: { trigger: Trigger | null; onOpenChange: (open: boolean) => void }) {
  const create = useCreateTrigger()
  const update = useUpdateTrigger()
  const mutation = trigger ? update : create

  const [name, setName] = useState(trigger?.name ?? "")
  const [kind, setKind] = useState<TriggerIn["kind"]>(trigger?.kind ?? "schedule")
  const [prNumber, setPrNumber] = useState(trigger?.pr_number?.toString() ?? "")
  const [schedule, setSchedule] = useState(trigger?.schedule ?? "")
  const [kinds, setKinds] = useState(trigger?.kinds ?? "")
  const [tier, setTier] = useState(trigger?.tier ?? "")
  const [onlyNames, setOnlyNames] = useState(trigger?.only_names ?? "")
  const [trials, setTrials] = useState(trigger?.trials?.toString() ?? "")
  const [until, setUntil] = useState<TriggerIn["until"]>(trigger?.until ?? "bundle")
  const [reuse, setReuse] = useState(trigger?.reuse ?? true)
  const [aa, setAa] = useState(trigger?.aa ?? false)
  const [tokenCap, setTokenCap] = useState(trigger?.token_cap?.toString() ?? "")
  const [eurCap, setEurCap] = useState(trigger?.eur_cap?.toString() ?? "")
  const [enabled, setEnabled] = useState(trigger?.enabled ?? false)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    const body: TriggerIn = {
      name: name.trim(),
      kind,
      schedule: kind === "pr" ? null : orNull(schedule),
      pr_number: kind === "pr" ? numberOrNull(prNumber, (s) => Number.parseInt(s, 10)) : null,
      kinds: orNull(kinds),
      tier: orNull(tier),
      only_names: orNull(onlyNames),
      trials: numberOrNull(trials, (s) => Number.parseInt(s, 10)),
      until,
      reuse,
      aa,
      token_cap: numberOrNull(tokenCap, (s) => Number.parseInt(s, 10)),
      eur_cap: numberOrNull(eurCap, Number.parseFloat),
      enabled,
    }
    const done = { onSuccess: () => onOpenChange(false) }
    if (trigger) update.mutate({ id: trigger.id, body }, done)
    else create.mutate(body, done)
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      <Field label="Name" htmlFor="trigger-name">
        <Input id="trigger-name" value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Kind">
          <Select value={kind} onValueChange={(v) => v && setKind(v as TriggerIn["kind"])} items={KIND_ITEMS}>
            <SelectTrigger aria-label="Kind" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {KIND_ITEMS.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        {kind === "pr" ? (
          <Field label="PR number" htmlFor="trigger-pr-number">
            <Input
              id="trigger-pr-number"
              type="number"
              min={1}
              value={prNumber}
              onChange={(e) => setPrNumber(e.target.value)}
            />
          </Field>
        ) : (
          <Field label="Schedule (cron)" htmlFor="trigger-schedule">
            <Input
              id="trigger-schedule"
              className="font-mono"
              placeholder="0 2 * * *"
              value={schedule}
              onChange={(e) => setSchedule(e.target.value)}
            />
          </Field>
        )}
        <Field label="Tier" htmlFor="trigger-tier">
          <Input id="trigger-tier" placeholder="regression" value={tier} onChange={(e) => setTier(e.target.value)} />
        </Field>
        <Field label="Kinds (comma-separated)" htmlFor="trigger-kinds">
          <Input id="trigger-kinds" value={kinds} onChange={(e) => setKinds(e.target.value)} />
        </Field>
      </div>
      <Field label="Only names (comma-separated)" htmlFor="trigger-only">
        <Input id="trigger-only" value={onlyNames} onChange={(e) => setOnlyNames(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Trials (empty: k)" htmlFor="trigger-trials">
          <Input
            id="trigger-trials"
            type="number"
            min={1}
            value={trials}
            onChange={(e) => setTrials(e.target.value)}
          />
        </Field>
        <Field label="Until">
          <Select value={until} onValueChange={(v) => v && setUntil(v as TriggerIn["until"])} items={UNTIL_ITEMS}>
            <SelectTrigger aria-label="Until" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {UNTIL_ITEMS.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field label="Token cap" htmlFor="trigger-token-cap">
          <Input
            id="trigger-token-cap"
            type="number"
            min={1}
            value={tokenCap}
            onChange={(e) => setTokenCap(e.target.value)}
          />
        </Field>
        <Field label="EUR cap" htmlFor="trigger-eur-cap">
          <Input
            id="trigger-eur-cap"
            type="number"
            min={0}
            step="any"
            value={eurCap}
            onChange={(e) => setEurCap(e.target.value)}
          />
        </Field>
      </div>
      <div className="flex gap-4 text-sm">
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={reuse} onChange={(e) => setReuse(e.target.checked)} />
          Reuse
        </label>
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={aa} onChange={(e) => setAa(e.target.checked)} />
          A/A
        </label>
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Enabled
        </label>
      </div>
      {mutation.error && (
        <p role="alert" className="text-sm text-destructive">
          {mutation.error instanceof ApiError ? mutation.error.message : "Something went wrong."}
        </p>
      )}
      <DialogFooter>
        <DialogClose render={<Button variant="outline" type="button" />}>Cancel</DialogClose>
        <Button type="submit" disabled={!name.trim() || (kind === "pr" && !prNumber.trim()) || mutation.isPending}>
          {mutation.isPending && <Loader2 className="animate-spin" />}
          Save
        </Button>
      </DialogFooter>
    </form>
  )
}
