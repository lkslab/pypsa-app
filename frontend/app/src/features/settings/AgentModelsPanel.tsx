/**
 * The instance-wide assistant connection (base URL + API key) and the
 * curated model table it feeds, one place to point the assistant at an
 * OpenAI-compatible endpoint, refresh its catalogue, and decide which of its
 * models the assistant may pick from. Each row carries the outcome of the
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
import type {
  AgentConnectionTestRequest,
  AgentConnectionTestResult,
  AgentDecisionTestRequest,
  AgentDecisionTestResult,
  AgentLLMSettingsUpdate,
  AgentModelEntry,
} from "@/lib/api/client"
import {
  showApiError,
  useAgentLLMSettings,
  useAgentModels,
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

/** The one-line outcome of a decision test, plain text. */
function decisionTestLine(r: AgentDecisionTestResult): string {
  switch (r.outcome) {
    case "ok":
      return "Decision answered"
    case "unreachable":
      return `Unreachable: ${r.message ?? "no response"}`
    case "key_rejected":
      return `Key rejected (${r.status_code ?? "?"}): ${r.message ?? "no detail"}`
    case "unparseable":
      return `Not a decision answer: ${r.message ?? "no detail"}`
  }
}

function ConnectionForm() {
  const { data } = useAgentLLMSettings()
  const update = useUpdateAgentLLMSettings()
  const [baseUrl, setBaseUrl] = useState<string | null>(null)
  const [apiKey, setApiKey] = useState("")
  const [decisionUrl, setDecisionUrl] = useState<string | null>(null)
  const [decisionKey, setDecisionKey] = useState("")
  const [decisionModel, setDecisionModel] = useState<string | null>(null)
  const test = useTestAgentConnection()
  const [result, setResult] = useState<AgentConnectionTestResult | null>(null)
  const decisionTest = useTestAgentDecision()
  const [decisionResult, setDecisionResult] = useState<AgentDecisionTestResult | null>(null)

  const resolvedBaseUrl = data?.base_url ?? ""
  const shownBaseUrl = baseUrl ?? resolvedBaseUrl
  const resolvedDecisionUrl = data?.decision_url ?? ""
  const shownDecisionUrl = decisionUrl ?? resolvedDecisionUrl
  const resolvedDecisionModel = data?.decision_model ?? ""
  const shownDecisionModel = decisionModel ?? resolvedDecisionModel
  const changed =
    !!data &&
    (shownBaseUrl !== resolvedBaseUrl ||
      apiKey.trim() !== "" ||
      shownDecisionUrl !== resolvedDecisionUrl ||
      decisionKey.trim() !== "" ||
      shownDecisionModel !== resolvedDecisionModel)

  const save = () => {
    const body: AgentLLMSettingsUpdate = {}
    if (shownBaseUrl !== resolvedBaseUrl) body.base_url = orNull(shownBaseUrl)
    // A blank key never clears the saved one, since the API cannot echo it back
    // to distinguish an untouched field from an intentional clear.
    if (apiKey.trim() !== "") body.api_key = apiKey.trim()
    if (shownDecisionUrl !== resolvedDecisionUrl) body.decision_url = orNull(shownDecisionUrl)
    if (decisionKey.trim() !== "") body.decision_api_key = decisionKey.trim()
    if (shownDecisionModel !== resolvedDecisionModel) body.decision_model = orNull(shownDecisionModel)
    update.mutate(body, {
      onSuccess: (saved) => {
        setApiKey("")
        setBaseUrl(null)
        setDecisionUrl(null)
        setDecisionKey("")
        setDecisionModel(null)
        setResult(saved.test)
        setDecisionResult(null)
        decisionTest.reset()
      },
    })
  }

  const runTest = () => {
    setResult(null)
    const body: AgentConnectionTestRequest = { base_url: shownBaseUrl.trim() }
    if (apiKey.trim() !== "") body.api_key = apiKey.trim()
    test.mutate(body, { onSuccess: setResult })
  }

  const runDecisionTest = () => {
    setDecisionResult(null)
    const body: AgentDecisionTestRequest = {
      decision_url: shownDecisionUrl.trim(),
      decision_model: shownDecisionModel.trim(),
    }
    if (decisionKey.trim() !== "") body.decision_api_key = decisionKey.trim()
    decisionTest.mutate(body, { onSuccess: setDecisionResult })
  }

  const clearDecisionResult = () => {
    setDecisionResult(null)
    decisionTest.reset()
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
      <div>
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
      <div className="flex flex-col gap-4 border-t pt-4">
        <div className="flex flex-col gap-0.5">
          <h3 className="text-sm font-medium">Decision model</h3>
          <p className="text-xs text-muted-foreground">
            A separate connection for the assistant&apos;s yes/no decisions.
          </p>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-decision-url">Decision endpoint URL</Label>
          <Input
            id="agent-decision-url"
            value={shownDecisionUrl}
            onChange={(e) => {
              setDecisionUrl(e.target.value)
              clearDecisionResult()
            }}
            placeholder="https://openrouter.ai/api/alpha/decisions"
            aria-describedby="agent-decision-url-description"
          />
          <FieldDescription id="agent-decision-url-description">
            Empty: structured yes/no on the decision model over the chat connection. Set: the Decisions API.
          </FieldDescription>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-decision-api-key">Decision API key</Label>
          <PasswordInput
            id="agent-decision-api-key"
            value={decisionKey}
            onChange={(value) => {
              setDecisionKey(value)
              clearDecisionResult()
            }}
            placeholder={data?.has_decision_api_key ? "Saved" : "sk-…"}
            aria-describedby="agent-decision-api-key-description"
          />
          <FieldDescription id="agent-decision-api-key-description">
            Empty inherits the chat key while both endpoints share a host.
          </FieldDescription>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-decision-model">Decision model</Label>
          <Input
            id="agent-decision-model"
            value={shownDecisionModel}
            onChange={(e) => {
              setDecisionModel(e.target.value)
              clearDecisionResult()
            }}
            placeholder="typesafe/jev-1.14"
            aria-describedby="agent-decision-model-description"
          />
          <FieldDescription id="agent-decision-model-description">
            Any model served behind a Decisions-API endpoint. Empty means the chat model answers the decisions.
          </FieldDescription>
        </div>
        <div>
          <Button
            variant="outline"
            onClick={runDecisionTest}
            disabled={shownDecisionModel.trim() === "" || decisionTest.isPending}
          >
            {decisionTest.isPending && <Loader2 className="size-4 animate-spin" />}
            Test decision model
          </Button>
        </div>
        {decisionResult && (
          <p
            role="status"
            className={cn("text-sm", decisionResult.outcome === "ok" ? "text-muted-foreground" : "text-warning")}
          >
            {decisionTestLine(decisionResult)}
          </p>
        )}
      </div>
      <div>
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
  const { data, isPending, isFetching, refetch } = useAgentModels()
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
    const result = await refetch()
    if (result.error) showApiError(result.error)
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
            <Button variant="outline" size="sm" onClick={onRefresh} disabled={isFetching}>
              {isFetching ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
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
