/** The pass^k settings and the per-model price table. */
import { useState, type FormEvent } from "react"
import { Plus, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { ApiError, type ModelPrice, type Settings } from "@/lib/api/client"
import { useSaveSettings, useSettings } from "@/lib/api/queries"
import { numberOrNull } from "@/lib/utils"

const PRICE_FIELDS = [
  ["input", "Input"],
  ["output", "Output"],
  ["cache_read", "Cache read"],
  ["cache_write", "Cache write"],
] as const

export function SettingsPanel() {
  const { data, error } = useSettings()
  if (!data) return <p className="p-4 text-sm text-muted-foreground">{error ? "Settings unavailable." : "Loading settings…"}</p>
  return <SettingsForm settings={data} />
}

function SettingsForm({ settings }: { settings: Settings }) {
  const save = useSaveSettings()
  const [k, setK] = useState(settings.k?.toString() ?? "")
  const [threshold, setThreshold] = useState(settings.threshold?.toString() ?? "")
  const [prices, setPrices] = useState<Record<string, ModelPrice>>(settings.prices ?? {})
  const [newModel, setNewModel] = useState("")

  // Cells whose text is empty or unparsable, keyed "model\u0000field".
  const [badCells, setBadCells] = useState<Set<string>>(new Set())

  const setPrice = (model: string, field: keyof ModelPrice, text: string) => {
    const value = text.trim() === "" ? Number.NaN : Number.parseFloat(text)
    const cell = `${model}\u0000${field}`
    setBadCells((prev) => {
      const next = new Set(prev)
      if (Number.isNaN(value)) next.add(cell)
      else next.delete(cell)
      return next
    })
    if (!Number.isNaN(value)) setPrices((prev) => ({ ...prev, [model]: { ...prev[model], [field]: value } }))
  }

  const addModel = () => {
    const model = newModel.trim()
    if (!model || model in prices) return
    setPrices((prev) => ({ ...prev, [model]: { input: 0, output: 0, cache_read: 0, cache_write: 0 } }))
    setNewModel("")
  }

  const removeModel = (model: string) => {
    setPrices((prev) => Object.fromEntries(Object.entries(prev).filter(([name]) => name !== model)))
    setBadCells((prev) => new Set([...prev].filter((cell) => !cell.startsWith(`${model}\u0000`))))
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (badCells.size > 0) return
    save.mutate({
      k: numberOrNull(k, (s) => Number.parseInt(s, 10)),
      threshold: numberOrNull(threshold, Number.parseFloat),
      prices,
    })
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-3 p-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <label className="text-sm font-medium" htmlFor="settings-k">
            k (trials a regression case must all pass)
          </label>
          <Input id="settings-k" type="number" min={1} className="w-28" value={k} onChange={(e) => setK(e.target.value)} />
        </div>
        <div className="flex flex-col gap-1.5">
          <label className="text-sm font-medium" htmlFor="settings-threshold">
            Pass threshold (0 to 1)
          </label>
          <Input
            id="settings-threshold"
            type="number"
            min={0}
            max={1}
            step="any"
            className="w-28"
            value={threshold}
            onChange={(e) => setThreshold(e.target.value)}
          />
        </div>
      </div>
      <div className="overflow-x-auto">
      <table className="w-max text-sm">
        <thead className="text-xs text-muted-foreground">
          <tr>
            <th className="min-w-48 py-1 pr-2 pl-0 text-left font-medium whitespace-nowrap">Model (EUR per million tokens)</th>
            {PRICE_FIELDS.map(([, label]) => (
              <th key={label} className="px-2 py-1 text-left font-medium">
                {label}
              </th>
            ))}
            <th className="w-8" />
          </tr>
        </thead>
        <tbody>
          {Object.entries(prices).map(([model, price]) => (
            <tr key={model}>
              <td className="min-w-48 py-1 pr-2 pl-0 font-mono text-xs whitespace-nowrap">{model}</td>
              {PRICE_FIELDS.map(([field, label]) => (
                <td key={field} className="px-2 py-1">
                  <Input
                    aria-label={`${model} ${field.replace("_", "-")}`}
                    type="number"
                    min={0}
                    step="any"
                    className="w-28"
                    title={label}
                    defaultValue={price[field]}
                    onChange={(e) => setPrice(model, field, e.target.value)}
                  />
                </td>
              ))}
              <td className="py-1 pr-1 pl-0">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={`Remove ${model} price`}
                  onClick={() => removeModel(model)}
                >
                  <Trash2 />
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <div className="flex items-center gap-2">
        <Input
          aria-label="New model name"
          placeholder="model name"
          className="h-7 w-48 px-3 py-0 font-mono text-xs md:text-xs"
          value={newModel}
          onChange={(e) => setNewModel(e.target.value)}
        />
        <Button type="button" variant="outline" size="sm" onClick={addModel} disabled={!newModel.trim()}>
          <Plus />
          Add model
        </Button>
      </div>
      {badCells.size > 0 && (
        <p role="alert" className="text-sm text-destructive">
          Fill in every price before saving.
        </p>
      )}
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {save.error instanceof ApiError ? save.error.message : "Something went wrong."}
        </p>
      )}
      <div>
        <Button type="submit" size="sm" disabled={save.isPending}>
          Save settings
        </Button>
      </div>
    </form>
  )
}
