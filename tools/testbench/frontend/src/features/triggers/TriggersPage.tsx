/** The Triggers page, trigger table, batch queue and settings. */
import { Fragment, useState } from "react"
import { ChevronDown, ChevronRight, Pencil, Play, Plus, Trash2 } from "lucide-react"
import { Header } from "@/components/shell/Header"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Switch } from "@/components/ui/switch"
import { ApiError, type BatchRow, type Trigger } from "@/lib/api/client"
import {
  useBatches,
  useCancelBatch,
  useDeleteTrigger,
  usePrAccess,
  toTriggerIn,
  useRunTrigger,
  useSettings,
  useTriggers,
  useUpdateTrigger,
} from "@/lib/api/queries"
import { SettingsPanel } from "./SettingsPanel"
import { TriggerDialog } from "./TriggerDialog"

type BadgeVariant = "default" | "secondary" | "destructive" | "outline"

const STATE_VARIANT: Record<string, BadgeVariant> = {
  queued: "secondary",
  running: "default",
  finished: "outline",
  failed: "destructive",
  cancelled: "secondary",
  skipped: "secondary",
}

function StateBadge({ state }: { state: string | null }) {
  if (!state) return <span className="text-muted-foreground">–</span>
  return <Badge variant={STATE_VARIANT[state] ?? "outline"}>{state}</Badge>
}

/** ISO timestamp as `YYYY-MM-DD HH:MM:SS` (UTC), without fractional seconds. */
function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "–"
  return value.replace("T", " ").replace(/(\.\d+)?(Z|[+-]00:00)?$/, "")
}

function filterSummary(trigger: Trigger): string {
  const parts = [
    trigger.tier && `tier ${trigger.tier}`,
    trigger.kinds && `kinds ${trigger.kinds}`,
    trigger.only_names && `only ${trigger.only_names}`,
  ].filter(Boolean)
  return parts.length > 0 ? parts.join(", ") : "all"
}

function capsSummary(trigger: Trigger): string {
  const parts = [
    trigger.token_cap != null && `${trigger.token_cap.toLocaleString("en")} tok`,
    trigger.eur_cap != null && `€${trigger.eur_cap}`,
  ].filter(Boolean)
  return parts.length > 0 ? parts.join(" / ") : "–"
}

const PR_ACCESS_VARS: Record<string, string> = {
  repo_url: "TESTBENCH_REPO_URL",
  repo_token: "TESTBENCH_REPO_TOKEN",
}

function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong."
}

export function TriggersPage() {
  const { data: triggers, error } = useTriggers()
  const [dialog, setDialog] = useState<{ open: boolean; trigger: Trigger | null }>({ open: false, trigger: null })
  const { data: settings } = useSettings()
  const update = useUpdateTrigger()
  const run = useRunTrigger()
  const remove = useDeleteTrigger()
  const { data: prAccess } = usePrAccess()
  const missing = prAccess ? Object.keys(PR_ACCESS_VARS).filter((key) => !prAccess[key]) : []

  const actionError = update.error ?? run.error ?? remove.error

  return (
    <div className="flex h-full flex-col">
      <Header breadcrumb="Triggers">
        <Button size="sm" onClick={() => setDialog({ open: true, trigger: null })}>
          <Plus className="size-4" />
          New trigger
        </Button>
      </Header>
      <div className="flex-1 overflow-auto">
        {actionError && (
          <p role="alert" className="px-3 pt-2 text-sm text-destructive">
            {errorText(actionError)}
          </p>
        )}
        {missing.length > 0 && (
          <p role="status" className="px-3 pt-2 text-sm text-muted-foreground">
            PR triggers cannot run until {missing.map((key) => PR_ACCESS_VARS[key]).join(" and ")}{" "}
            {missing.length > 1 ? "are" : "is"} set on the console.
          </p>
        )}
        <section aria-label="Triggers">
          {!triggers ? (
            <p className="p-4 text-sm text-muted-foreground">{error ? errorText(error) : "Loading triggers…"}</p>
          ) : triggers.length === 0 ? (
            <p className="p-4 text-sm text-muted-foreground">No triggers yet.</p>
          ) : (
            <table className="w-full text-sm whitespace-nowrap">
              <thead className="bg-canvas text-xs text-muted-foreground">
                <tr className="border-b border-border">
                  <th className="px-3 py-2 text-left font-medium">Name</th>
                  <th className="px-3 py-2 text-left font-medium">Schedule</th>
                  <th className="px-3 py-2 text-left font-medium">Filter</th>
                  <th className="px-3 py-2 text-right font-medium">Trials</th>
                  <th className="px-3 py-2 text-left font-medium">Caps</th>
                  <th className="px-3 py-2 text-left font-medium">Enabled</th>
                  <th className="px-3 py-2 text-left font-medium">Last batch</th>
                  <th className="px-3 py-2 text-left font-medium">Last state</th>
                  <th className="px-3 py-2 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody>
                {triggers.map((trigger) => (
                  <tr key={trigger.id} className="border-b border-border last:border-0">
                    <td className="px-3 py-2">{trigger.name}</td>
                    <td className="px-3 py-2 font-mono text-xs">
                      {trigger.kind === "pr" ? (
                        `PR #${trigger.pr_number}`
                      ) : (
                        (trigger.schedule ?? <span className="text-muted-foreground">manual</span>)
                      )}
                    </td>
                    <td className="px-3 py-2">{filterSummary(trigger)}</td>
                    <td className="px-3 py-2 text-right">
                      {trigger.trials ?? (
                        <span className="text-muted-foreground">
                          {settings?.k != null ? `k (${settings.k})` : "1 (k unset)"}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{capsSummary(trigger)}</td>
                    <td className="px-3 py-2">
                      <Switch
                        aria-label={`Enable ${trigger.name}`}
                        checked={trigger.enabled}
                        disabled={update.isPending}
                        onCheckedChange={(enabled) =>
                          update.mutate({ id: trigger.id, body: { ...toTriggerIn(trigger), enabled } })
                        }
                      />
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{trigger.last_batch ?? "–"}</td>
                    <td className="px-3 py-2">
                      <StateBadge state={trigger.last_state ?? null} />
                    </td>
                    <td className="px-3 py-2 text-right">
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Edit ${trigger.name}`}
                        onClick={() => setDialog({ open: true, trigger })}
                      >
                        <Pencil />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Run ${trigger.name} now`}
                        disabled={run.isPending || (trigger.kind === "pr" && missing.length > 0)}
                        onClick={() => run.mutate(trigger.id)}
                      >
                        <Play />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Delete ${trigger.name}`}
                        disabled={remove.isPending}
                        onClick={() => {
                          if (window.confirm(`Delete trigger "${trigger.name}"?`)) remove.mutate(trigger.id)
                        }}
                      >
                        <Trash2 />
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
        <h2 className="px-3 pt-4 pb-1 text-sm font-medium">Batches</h2>
        <BatchesTable triggers={triggers ?? []} />
        <h2 className="px-3 pt-4 text-sm font-medium">Settings</h2>
        <SettingsPanel />
      </div>
      <TriggerDialog
        open={dialog.open}
        onOpenChange={(open) => setDialog((prev) => ({ ...prev, open }))}
        trigger={dialog.trigger}
      />
    </div>
  )
}

const ACTIVE_STATES: BatchRow["state"][] = ["queued", "running"]

function BatchesTable({ triggers }: { triggers: Trigger[] }) {
  const { data: batches, error } = useBatches()
  const cancel = useCancelBatch()
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const names = new Map(triggers.map((t) => [t.id, t.name]))

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  if (!batches) {
    return <p className="p-4 text-sm text-muted-foreground">{error ? errorText(error) : "Loading batches…"}</p>
  }
  if (batches.length === 0) return <p className="px-3 py-2 text-sm text-muted-foreground">No batches yet.</p>

  return (
    <section aria-label="Batches">
      {cancel.error && (
        <p role="alert" className="px-3 text-sm text-destructive">
          {errorText(cancel.error)}
        </p>
      )}
      <table className="w-full text-sm whitespace-nowrap">
        <thead className="bg-canvas text-xs text-muted-foreground">
          <tr className="border-b border-border">
            <th className="px-3 py-2 text-left font-medium">Batch</th>
            <th className="px-3 py-2 text-left font-medium">Trigger</th>
            <th className="px-3 py-2 text-left font-medium">State</th>
            <th className="px-3 py-2 text-left font-medium">Reason</th>
            <th className="px-3 py-2 text-right font-medium">Exit code</th>
            <th className="px-3 py-2 text-left font-medium">Started</th>
            <th className="px-3 py-2 text-right font-medium">Actions</th>
          </tr>
        </thead>
        <tbody>
          {batches.map((batch) => {
            const open = expanded.has(batch.batch)
            return (
              <Fragment key={batch.batch}>
                <tr className="border-b border-border last:border-0">
                  <td className="px-3 py-2 font-mono text-xs">
                    {batch.batch}
                    {batch.pr_number != null && (
                      <div className="text-muted-foreground">
                        PR #{batch.pr_number}
                        {batch.pr_sha ? ` @ ${batch.pr_sha.slice(0, 7)}` : ""}
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-2">
                    {batch.trigger_id !== null ? (names.get(batch.trigger_id) ?? `#${batch.trigger_id}`) : "–"}
                  </td>
                  <td className="px-3 py-2">
                    <StateBadge state={batch.state} />
                    {batch.aa && (
                      <Badge variant="outline" className="ml-1">
                        A/A
                      </Badge>
                    )}
                  </td>
                  <td className="px-3 py-2">{batch.reason ?? "–"}</td>
                  <td className="px-3 py-2 text-right font-mono text-xs">{batch.exit_code ?? "–"}</td>
                  <td className="px-3 py-2 text-muted-foreground">{formatTimestamp(batch.started_at)}</td>
                  <td className="px-3 py-2 text-right">
                    {batch.stderr_tail && (
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`${open ? "Hide" : "Show"} stderr of ${batch.batch}`}
                        aria-expanded={open}
                        onClick={() => toggle(batch.batch)}
                      >
                        {open ? <ChevronDown /> : <ChevronRight />}
                      </Button>
                    )}
                    {ACTIVE_STATES.includes(batch.state) && (
                      <Button
                        variant="outline"
                        size="xs"
                        aria-label={`Cancel batch ${batch.batch}`}
                        disabled={cancel.isPending}
                        onClick={() => cancel.mutate(batch.batch)}
                      >
                        Cancel
                      </Button>
                    )}
                  </td>
                </tr>
                {open && batch.stderr_tail && (
                  <tr className="border-b border-border">
                    <td colSpan={7} className="px-3 py-2">
                      <pre className="max-h-64 overflow-auto rounded bg-muted p-2 font-mono text-xs whitespace-pre-wrap">
                        {batch.stderr_tail}
                      </pre>
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </section>
  )
}
