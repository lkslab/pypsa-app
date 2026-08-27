import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import type { AgentLLMSettingsUpdate } from "@/lib/api/client"
import { useAgentLLMSettings, useUpdateAgentLLMSettings } from "@/lib/api/queries"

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
    <Card>
      <CardHeader>
        <CardTitle>Assistant model</CardTitle>
      </CardHeader>
      <CardContent>
      <div className="flex flex-col gap-3">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-base-url">Base URL</Label>
          <Input
            id="agent-base-url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://api.openai.com/v1"
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-api-key">API key</Label>
          <Input
            id="agent-api-key"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder="sk-…"
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="agent-models">Models</Label>
          <Input
            id="agent-models"
            value={models}
            onChange={(e) => setModels(e.target.value)}
            placeholder="gpt-4o, gpt-4o-mini"
          />
          <p className="text-xs text-muted-foreground">Comma-separated. The first is the default.</p>
        </div>
        <div>
          <Button onClick={save} disabled={!changed || update.isPending}>
            Save
          </Button>
        </div>
      </div>
      </CardContent>
    </Card>
  )
}
