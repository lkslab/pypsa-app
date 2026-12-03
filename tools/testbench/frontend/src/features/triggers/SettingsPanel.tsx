/** The pass^k settings and the sim and judge token rates. */
import { useState, type FormEvent } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { ApiError, type ModelPrice, type SettingsOut } from "@/lib/api/client"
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

type Rates = Record<(typeof PRICE_FIELDS)[number][0], string>

const ROLE_LABELS: Record<string, string> = { sim: "Sim", judge: "Judge" }

function roleLabel(roles: string[] | undefined): string {
  const names = (roles ?? []).map((role) => ROLE_LABELS[role] ?? role)
  return names.length > 1 ? `${names[0]} and ${names.slice(1).join(" and ").toLowerCase()}` : (names[0] ?? "")
}

/** The parsed rates of one row: null when every cell is empty (no rate
 *  set), undefined while only some are filled or a cell is unparsable. */
function parseRates(rates: Rates): ModelPrice | null | undefined {
  if (PRICE_FIELDS.every(([field]) => rates[field].trim() === "")) return null
  const parsed = PRICE_FIELDS.map(([field]) => [field, rates[field].trim() === "" ? Number.NaN : Number(rates[field])] as const)
  if (parsed.some(([, value]) => Number.isNaN(value))) return undefined
  return Object.fromEntries(parsed) as ModelPrice
}

function SettingsForm({ settings }: { settings: SettingsOut }) {
  const save = useSaveSettings()
  const [k, setK] = useState(settings.k?.toString() ?? "")
  const [threshold, setThreshold] = useState(settings.threshold?.toString() ?? "")
  const [cells, setCells] = useState<Record<string, Rates>>(() =>
    Object.fromEntries(
      Object.entries(settings.prices ?? {}).map(([model, price]) => [
        model,
        Object.fromEntries(PRICE_FIELDS.map(([field]) => [field, price ? String(price[field]) : ""])) as Rates,
      ]),
    ),
  )
  const [attempted, setAttempted] = useState(false)

  const setCell = (model: string, field: keyof ModelPrice, text: string) =>
    setCells((prev) => ({ ...prev, [model]: { ...prev[model], [field]: text } }))

  const parsed = Object.fromEntries(Object.entries(cells).map(([model, rates]) => [model, parseRates(rates)]))
  const incomplete = Object.values(parsed).some((price) => price === undefined)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    setAttempted(true)
    if (incomplete) return
    save.mutate({
      k: numberOrNull(k, (s) => Number.parseInt(s, 10)),
      threshold: numberOrNull(threshold, Number.parseFloat),
      prices: parsed as Record<string, ModelPrice | null>,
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
            <th className="min-w-48 py-1 pr-2 pl-0 text-left font-medium whitespace-nowrap">Rates (EUR per million tokens)</th>
            {PRICE_FIELDS.map(([, label]) => (
              <th key={label} className="px-2 py-1 text-left font-medium">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {Object.entries(cells).map(([model, rates]) => (
            <tr key={model}>
              <td className="min-w-48 py-1 pr-2 pl-0 whitespace-nowrap">
                <span className="block text-xs font-medium">{roleLabel(settings.price_roles?.[model])}</span>
                <span className="font-mono text-xs text-muted-foreground">{model}</span>
              </td>
              {PRICE_FIELDS.map(([field, label]) => (
                <td key={field} className="px-2 py-1">
                  <Input
                    aria-label={`${model} ${field.replace("_", "-")}`}
                    type="number"
                    min={0}
                    step="any"
                    className="w-28"
                    title={label}
                    value={rates[field]}
                    onChange={(e) => setCell(model, field, e.target.value)}
                  />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      {attempted && incomplete && (
        <p role="alert" className="text-sm text-destructive">
          Fill in every price of a row, or leave the whole row empty.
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
