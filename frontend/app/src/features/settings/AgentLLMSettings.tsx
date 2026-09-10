import { useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { PasswordInput } from "@/components/password-input"
import type { AgentLLMSettingsUpdate } from "@/lib/api/client"
import { useAgentLLMSettings, useUpdateAgentLLMSettings } from "@/lib/api/queries"
import { SettingsSection } from "./SettingsSection"

/** A comma list mirrors the stored order, so join and split stay symmetric. */
const joinModels = (models: string[]) => models.join(", ")
const splitModels = (input: string) =>
  input
    .split(",")
    .map((m) => m.trim())
    .filter(Boolean)

/** A blank input clears the override, so it goes to the server as null. */
const orNull = (value: string) => (value.trim() === "" ? null : value.trim())

export function AgentLLMSettings() {
  const { data } = useAgentLLMSettings()
  const update = useUpdateAgentLLMSettings()

  const [baseUrl, setBaseUrl] = useState("")
  const [apiKey, setApiKey] = useState("")
  const [models, setModels] = useState("")

  // Reload the form whenever the saved values change, including after a save.
  useEffect(() => {
    if (!data) return
    setBaseUrl(data.base_url)
    setApiKey(data.api_key ?? "")
    setModels(joinModels(data.models))
  }, [data])

  const changed =
    !!data &&
    (baseUrl !== data.base_url || apiKey !== (data.api_key ?? "") || models !== joinModels(data.models))

  const save = () => {
    const parsedModels = splitModels(models)
    const body: AgentLLMSettingsUpdate = {
      base_url: orNull(baseUrl),
      api_key: orNull(apiKey),
      models: parsedModels.length ? parsedModels : null,
    }
    update.mutate(body)
  }

  return (
    <SettingsSection title="Assistant model" description="Any OpenAI-compatible endpoint.">
      <div className="flex max-w-sm flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-base-url">Base URL</Label>
          <Input
            id="agent-base-url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://openrouter.ai/api/v1"
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-api-key">API key</Label>
          <PasswordInput
            id="agent-api-key"
            value={apiKey}
            onChange={setApiKey}
            placeholder="sk-…"
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-models">Models</Label>
          <Input
            id="agent-models"
            value={models}
            onChange={(e) => setModels(e.target.value)}
            placeholder="z-ai/glm-5.3-flash"
          />
          <p className="text-xs text-muted-foreground">Comma-separated. The first is the default.</p>
        </div>
        <div>
          <Button onClick={save} disabled={!changed || update.isPending}>
            {update.isPending && <Loader2 className="size-4 animate-spin" />}
            Save
          </Button>
        </div>
      </div>
    </SettingsSection>
  )
}
