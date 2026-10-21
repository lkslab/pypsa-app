/**
 * The instance-wide assistant connections and the curated model table the
 * chat one feeds: one place to point the assistant at an OpenAI-compatible
 * endpoint, give the decision model (Jev) a connection of its own or leave it
 * on chat's, refresh the catalogue, and decide which of its models the
 * assistant may pick from. Each row carries the outcome of the
 * last probe of that model (Verified or Refused, with when it was checked),
 * a model the endpoint does not list is badged Unlisted, and a model the
 * endpoint serves without listing is enabled through the Add model id field.
 * While the first probe was refused and there is no default, a notice shows
 * the provider's reason. Mounted in Admin > Models and, in
 * local mode only, in Settings; the connection form renders card-free and
 * only the model table carries its own `Card`, so either caller can drop
 * this straight into a plain section without doubling up on containers.
 */
import { useMemo, useRef, useState } from "react"
import { ChevronRight, Loader2, Plus, RefreshCw, Star } from "lucide-react"
import { toast } from "sonner"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { FieldDescription } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { PasswordInput } from "@/components/password-input"
import { SearchInput } from "@/components/list-controls"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { AgentConnectionTestRequest, AgentConnectionTestResult, AgentLLMSettingsUpdate, AgentModelEntry } from "@/lib/api/client"
import {
  showApiError,
  useAgentLLMSettings,
  useAgentModels,
  useRefreshAgentModels,
  useTestAgentConnection,
  useTestAgentDecision,
  useUpdateAgentLLMSettings,
  useUpdateAgentModel,
} from "@/lib/api/queries"
import { compactTokens, formatRelative } from "@/lib/format"
import { splitModelId } from "@/lib/model-names"
import { cn } from "@/lib/utils"

/** A blank input clears the base URL or decision model override, so it goes to the server as null. */
const orNull = (value: string) => (value.trim() === "" ? null : value.trim())

/** The one-line outcome of a decision test: ok carries no model count. */
function decisionTestLine(r: AgentConnectionTestResult): string {
  return r.outcome === "ok" ? "Decision model answered" : testLine(r)
}

/** The one-line outcome of a connection test, plain text. */
function testLine(r: AgentConnectionTestResult): string {
  switch (r.outcome) {
    case "ok": {
      const n = r.model_count ?? 0
      return `Reachable · ${n} ${n === 1 ? "model" : "models"} listed`
    }
    case "unreachable":
      return `Unreachable: ${r.message ?? "no response"}`
    case "key_rejected":
      return `Key rejected (${r.status_code ?? "?"}): ${r.message ?? "no detail"}`
  }
}

function ConnectionForm() {
  const { data } = useAgentLLMSettings()
  const update = useUpdateAgentLLMSettings()
  const [baseUrl, setBaseUrl] = useState<string | null>(null)
  const [apiKey, setApiKey] = useState("")
  const [decisionBaseUrl, setDecisionBaseUrl] = useState<string | null>(null)
  const [decisionApiKey, setDecisionApiKey] = useState("")
  const [decisionModel, setDecisionModel] = useState<string | null>(null)
  const test = useTestAgentConnection()
  const testDecision = useTestAgentDecision()
  const [result, setResult] = useState<AgentConnectionTestResult | null>(null)
  const [decisionResult, setDecisionResult] = useState<AgentConnectionTestResult | null>(null)

  const resolvedBaseUrl = data?.base_url ?? ""
  const shownBaseUrl = baseUrl ?? resolvedBaseUrl
  const resolvedDecisionBaseUrl = data?.decision_base_url ?? ""
  const shownDecisionBaseUrl = decisionBaseUrl ?? resolvedDecisionBaseUrl
  const resolvedDecisionModel = data?.decision_model ?? ""
  const shownDecisionModel = decisionModel ?? resolvedDecisionModel
  const mirrorsChat = data?.decision_mirrors_chat ?? true
  // An edit that would give the decision role a connection of its own.
  const decisionEdited = shownDecisionBaseUrl !== resolvedDecisionBaseUrl || decisionApiKey.trim() !== ""
  const changed =
    !!data &&
    (shownBaseUrl !== resolvedBaseUrl ||
      apiKey.trim() !== "" ||
      decisionEdited ||
      shownDecisionModel !== resolvedDecisionModel)

  const save = () => {
    const body: AgentLLMSettingsUpdate = {}
    if (shownBaseUrl !== resolvedBaseUrl) body.base_url = orNull(shownBaseUrl)
    // A blank key never clears the saved one, since the API cannot echo it back
    // to distinguish an untouched field from an intentional clear.
    if (apiKey.trim() !== "") body.api_key = apiKey.trim()
    if (shownDecisionBaseUrl !== resolvedDecisionBaseUrl) body.decision_base_url = orNull(shownDecisionBaseUrl)
    if (decisionApiKey.trim() !== "") body.decision_api_key = decisionApiKey.trim()
    if (shownDecisionModel !== resolvedDecisionModel) body.decision_model = orNull(shownDecisionModel)
    update.mutate(body, {
      onSuccess: (saved) => {
        setApiKey("")
        setBaseUrl(null)
        setDecisionApiKey("")
        setDecisionBaseUrl(null)
        setDecisionModel(null)
        setResult(saved.test)
      },
    })
  }

  /** Back to the chat connection: the only way to drop a saved decision key, since a blank one never clears. */
  const useChatConnection = () => {
    update.mutate(
      { decision_base_url: null, decision_api_key: null },
      {
        onSuccess: () => {
          setDecisionApiKey("")
          setDecisionBaseUrl(null)
          setDecisionResult(null)
        },
      },
    )
  }

  const runTest = () => {
    setResult(null)
    const body: AgentConnectionTestRequest = { base_url: shownBaseUrl.trim() }
    if (apiKey.trim() !== "") body.api_key = apiKey.trim()
    test.mutate(body, { onSuccess: setResult })
  }

  /** Tests what a save would put in effect: the shown URL once anything here is edited, else the connection in effect. */
  const runDecisionTest = () => {
    setDecisionResult(null)
    const body: AgentConnectionTestRequest = {}
    if (decisionEdited) body.base_url = shownDecisionBaseUrl.trim()
    if (decisionApiKey.trim() !== "") body.api_key = decisionApiKey.trim()
    testDecision.mutate(body, { onSuccess: setDecisionResult })
  }

  return (
    <div className="flex max-w-sm flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-base-url">Base URL</Label>
        <Input
          id="agent-base-url"
          value={shownBaseUrl}
          onChange={(e) => {
            setBaseUrl(e.target.value)
            setResult(null)
            test.reset()
          }}
          placeholder="https://openrouter.ai/api/v1"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-api-key">API key</Label>
        <PasswordInput
          id="agent-api-key"
          value={apiKey}
          onChange={(value) => {
            setApiKey(value)
            setResult(null)
            test.reset()
          }}
          placeholder={data?.has_api_key ? "Saved" : "sk-…"}
        />
      </div>
      <div className="flex gap-2">
        <Button
          variant="outline"
          onClick={runTest}
          disabled={shownBaseUrl.trim() === "" || test.isPending}
        >
          {test.isPending && <Loader2 className="size-4 animate-spin" />}
          Test connection
        </Button>
      </div>
      {result && (
        <p
          role="status"
          className={cn("text-sm", result.outcome === "ok" ? "text-muted-foreground" : "text-warning")}
        >
          {testLine(result)}
        </p>
      )}

      <div className="flex flex-col gap-1 border-t pt-4">
        <h3 className="text-sm font-medium">Decisions</h3>
        <p className="text-sm text-muted-foreground">
          {mirrorsChat
            ? "Jev, the decision model, uses the chat connection. A key or URL here gives it its own."
            : "Jev, the decision model, has its own connection."}
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-decision-base-url">Decision base URL</Label>
        <Input
          id="agent-decision-base-url"
          value={shownDecisionBaseUrl}
          onChange={(e) => {
            setDecisionBaseUrl(e.target.value)
            setDecisionResult(null)
            testDecision.reset()
          }}
          placeholder="https://openrouter.ai/api/v1"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-decision-api-key">Decision API key</Label>
        <PasswordInput
          id="agent-decision-api-key"
          value={decisionApiKey}
          onChange={(value) => {
            setDecisionApiKey(value)
            setDecisionResult(null)
            testDecision.reset()
          }}
          placeholder={mirrorsChat ? "Same as chat" : data?.decision_has_api_key ? "Saved" : "sk-…"}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-decision-model">
          Decision model <span className="font-normal text-muted-foreground">(optional)</span>
        </Label>
        <Input
          id="agent-decision-model"
          value={shownDecisionModel}
          onChange={(e) => setDecisionModel(e.target.value)}
          placeholder="gpt-4o-mini"
          aria-describedby="agent-decision-model-description"
        />
        <FieldDescription id="agent-decision-model-description">
          Empty means the chat model emulates decisions.
        </FieldDescription>
      </div>
      <div className="flex gap-2">
        <Button
          variant="outline"
          onClick={runDecisionTest}
          disabled={resolvedDecisionModel === "" || testDecision.isPending}
        >
          {testDecision.isPending && <Loader2 className="size-4 animate-spin" />}
          Test decisions
        </Button>
        {!!data && !mirrorsChat && (
          <Button variant="ghost" onClick={useChatConnection} disabled={update.isPending}>
            Use chat connection
          </Button>
        )}
      </div>
      {decisionResult && (
        <p
          role="status"
          className={cn("text-sm", decisionResult.outcome === "ok" ? "text-muted-foreground" : "text-warning")}
        >
          {decisionTestLine(decisionResult)}
        </p>
      )}

      <div className="flex gap-2 border-t pt-4">
        <Button onClick={save} disabled={!changed || update.isPending}>
          {update.isPending && <Loader2 className="size-4 animate-spin" />}
          Save
        </Button>
      </div>
    </div>
  )
}

/** `""` (unlabelled) first, the rest alphabetically. */
function comparePrefixes(a: string, b: string): number {
  if (a === b) return 0
  if (a === "") return -1
  if (b === "") return 1
  return a.localeCompare(b)
}

/** Enables a model id the endpoint's list may not carry. */
function AddModelField() {
  const add = useUpdateAgentModel()
  const [id, setId] = useState("")
  const trimmed = id.trim()

  const submit = () => {
    if (trimmed === "") return
    add.mutate({ id: trimmed, enabled: true }, { onSuccess: () => setId("") })
  }

  return (
    <form
      className="flex items-end gap-2"
      onSubmit={(e) => {
        e.preventDefault()
        submit()
      }}
    >
      <div className="flex max-w-sm flex-1 flex-col gap-1.5">
        <Label htmlFor="agent-add-model">Add model id</Label>
        <Input
          id="agent-add-model"
          value={id}
          onChange={(e) => setId(e.target.value)}
          placeholder="gpt-4o-mini"
          aria-describedby="agent-add-model-description"
        />
        <FieldDescription id="agent-add-model-description">
          For a model the endpoint serves without listing it.
        </FieldDescription>
      </div>
      <Button type="submit" variant="outline" disabled={trimmed === "" || add.isPending}>
        {add.isPending ? <Loader2 className="size-4 animate-spin" /> : <Plus className="size-4" />}
        Enable model
      </Button>
    </form>
  )
}

function ModelRow({ model }: { model: AgentModelEntry }) {
  const update = useUpdateAgentModel()
  const { prefix, name } = splitModelId(model.id)

  const switchEl = (
    <Switch
      checked={model.enabled}
      disabled={model.default}
      onCheckedChange={(checked) => update.mutate({ id: model.id, enabled: checked })}
      aria-label={`${model.enabled ? "Disable" : "Enable"} ${model.id}`}
    />
  )

  return (
    <div className="flex items-center gap-3 border-b px-3 py-2 text-sm last:border-b-0">
      <div className="flex w-6 shrink-0 justify-center">
        {model.enabled && (
          <button
            type="button"
            aria-label={model.default ? `${model.id} is the default model` : `Make ${model.id} the default`}
            aria-pressed={model.default}
            disabled={model.default}
            onClick={() =>
              update.mutate(
                { id: model.id, default: true },
                {
                  onSuccess: (view) => {
                    // The star moves even for a refused model.
                    const row = view.models.find((m) => m.id === model.id)
                    if (row?.probe_status === "refused") {
                      toast.warning(
                        `${model.id} is now the default, but the provider refused it${row.probe_message ? `: ${row.probe_message}` : ""}`,
                      )
                    }
                  },
                },
              )
            }
            className="text-muted-foreground hover:text-foreground disabled:cursor-default"
          >
            <Star className="size-4" fill={model.default ? "currentColor" : "none"} />
          </button>
        )}
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <div className="flex min-w-0 items-baseline gap-2">
          {/* Only the prefix shrinks when the row is tight, never the name. */}
          <span className="shrink-0 truncate font-medium">{name}</span>
          {prefix && <span className="min-w-0 truncate text-xs text-muted-foreground">{prefix}</span>}
          {model.probe_status === "ok" && (
            <Badge variant="success" className="shrink-0 self-center">Verified</Badge>
          )}
          {model.probe_status === "refused" && (
            <Badge variant="destructive" className="shrink-0 self-center">Refused</Badge>
          )}
          {!model.available && (
            <Tooltip>
              <TooltipTrigger render={<span className="shrink-0 self-center" />}>
                <Badge variant="secondary">Unlisted</Badge>
              </TooltipTrigger>
              <TooltipContent>Not in the endpoint's model list, offered to the assistant anyway</TooltipContent>
            </Tooltip>
          )}
        </div>
        {model.probe_status && (
          <div className="flex min-w-0 items-baseline gap-2 text-xs text-muted-foreground">
            {model.probe_status === "refused" && model.probe_message && (
              <span className="min-w-0 truncate text-destructive" title={model.probe_message}>
                {model.probe_message}
              </span>
            )}
            {model.probe_checked_at && (
              <span className="shrink-0">checked {formatRelative(model.probe_checked_at)}</span>
            )}
          </div>
        )}
      </div>
      <span className="w-14 shrink-0 text-right text-xs text-muted-foreground">
        {model.context_length !== null ? compactTokens(model.context_length) : "–"}
      </span>
      {model.default ? (
        <Tooltip>
          <TooltipTrigger render={<span />}>{switchEl}</TooltipTrigger>
          <TooltipContent>Star another model to change the default</TooltipContent>
        </Tooltip>
      ) : (
        switchEl
      )}
    </div>
  )
}

function GroupSection({
  prefix,
  models,
  open,
  onOpenChange,
}: {
  prefix: string
  models: AgentModelEntry[]
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const enabledCount = models.filter((m) => m.enabled).length
  return (
    <Collapsible open={open} onOpenChange={onOpenChange}>
      <CollapsibleTrigger className="flex w-full items-center justify-between gap-2 border-b bg-muted/40 px-3 py-1.5 text-left text-xs font-medium text-muted-foreground">
        <span className="flex min-w-0 items-center gap-1.5">
          <ChevronRight className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")} />
          <span className="truncate">{prefix}</span>
        </span>
        <span className="shrink-0">{enabledCount} enabled</span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        {models.map((model) => (
          <ModelRow key={model.id} model={model} />
        ))}
      </CollapsibleContent>
    </Collapsible>
  )
}

export function AgentModelsPanel() {
  const { data, isPending } = useAgentModels()
  const refreshModels = useRefreshAgentModels()
  const [refreshing, setRefreshing] = useState(false)
  const [search, setSearch] = useState("")
  const [enabledOnly, setEnabledOnly] = useState(false)
  const [openOverrides, setOpenOverrides] = useState<Record<string, boolean>>({})

  const models = useMemo(() => data?.models ?? [], [data])
  const searching = search.trim() !== ""
  const refusal = data?.bootstrap_refusal
  const noDefault = !isPending && !models.some((m) => m.default)

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return models.filter(
      (m) => (!enabledOnly || m.enabled) && (q === "" || m.id.toLowerCase().includes(q)),
    )
  }, [models, search, enabledOnly])

  const groups = useMemo(() => {
    const byPrefix = new Map<string, AgentModelEntry[]>()
    for (const m of filtered) {
      const { prefix } = splitModelId(m.id)
      const group = byPrefix.get(prefix)
      if (group) group.push(m)
      else byPrefix.set(prefix, [m])
    }
    return [...byPrefix.entries()].sort((a, b) => comparePrefixes(a[0], b[0]))
  }, [filtered])

  // A group defaults open the first time its data is seen holding an enabled
  // model, taken once from the first load and never recomputed on a later
  // refetch, so disabling a group's last enabled model doesn't collapse it
  // out from under the admin, and filtering never resets a manually
  // collapsed or expanded group either.
  const defaultOpenRef = useRef<Map<string, boolean> | null>(null)
  if (defaultOpenRef.current === null && data) {
    const hasEnabled = new Map<string, boolean>()
    for (const m of data.models) {
      const { prefix } = splitModelId(m.id)
      if (m.enabled) hasEnabled.set(prefix, true)
    }
    defaultOpenRef.current = hasEnabled
  }
  const defaultOpen = defaultOpenRef.current ?? new Map<string, boolean>()

  const onRefresh = async () => {
    setRefreshing(true)
    try {
      await refreshModels()
    } catch (err) {
      showApiError(err)
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <ConnectionForm />

      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <SearchInput
              className="w-56"
              inputClassName="h-8"
              value={search}
              onChange={setSearch}
              placeholder="Search models"
              aria-label="Search models"
            />
            <ToggleGroup
              variant="outline"
              spacing={0}
              size="sm"
              value={[enabledOnly ? "enabled" : "all"]}
              onValueChange={(v) => v[0] && setEnabledOnly(v[0] === "enabled")}
            >
              <ToggleGroupItem value="all">All</ToggleGroupItem>
              <ToggleGroupItem value="enabled">Enabled</ToggleGroupItem>
            </ToggleGroup>
            <Button variant="outline" size="sm" onClick={onRefresh} disabled={refreshing}>
              {refreshing ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
              Refresh
            </Button>
          </div>
        </div>

        {data?.error && (
          <Alert variant="destructive">
            <AlertDescription>{data.error}</AlertDescription>
          </Alert>
        )}

        {noDefault && refusal && (
          <Alert variant="destructive">
            <AlertTitle>No default model yet</AlertTitle>
            <AlertDescription>
              The provider refused the first model it listed: {refusal.message} (checked{" "}
              {formatRelative(refusal.checked_at)}). Enable a model id below, or enable one and star it.
            </AlertDescription>
          </Alert>
        )}

        {!isPending && (
          <Card className="gap-0 py-0">
            {groups.map(([prefix, groupModels]) => (
              <GroupSection
                key={prefix}
                prefix={prefix}
                models={groupModels}
                open={searching ? true : (openOverrides[prefix] ?? defaultOpen.get(prefix) ?? false)}
                onOpenChange={(open) => setOpenOverrides((prev) => ({ ...prev, [prefix]: open }))}
              />
            ))}
          </Card>
        )}

        <AddModelField />
      </div>
    </div>
  )
}
