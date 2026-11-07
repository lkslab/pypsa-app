/**
 * The model shown with the composer, session-agnostic. A single configured model
 * renders as a plain label, two or more become a searchable Popover + Command
 * picker. `onChange` gets the raw model string. The default-to-null mapping stays
 * with the caller, so the session follows a later change of the instance default.
 * Nothing renders without a value.
 */
import { useState } from "react"
import { Check, ChevronDown } from "lucide-react"
import { Link } from "react-router"
import { Badge } from "@/components/ui/badge"
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { commandScore } from "@/lib/command-score"
import { modelsTarget, shortNames, splitModelId } from "@/lib/model-names"
import { cn } from "@/lib/utils"
import { useAuth } from "@/stores/auth"
import { openSettings } from "@/stores/dialogs"

const footerClass =
  "block w-full border-t px-3 py-2 text-left text-xs text-muted-foreground hover:bg-list-item-hover hover:text-foreground"

/** cmdk-style ranking over the full id plus its short name, matching the palette's own filter. */
function filterModels(
  ids: readonly string[],
  names: Record<string, string>,
  query: string,
): string[] {
  const q = query.trim()
  if (!q) return [...ids]
  return ids
    .map((id) => ({ id, score: commandScore(id, q, [names[id]]) }))
    .filter(({ score }) => score > 0)
    .sort((a, b) => b.score - a.score)
    .map(({ id }) => id)
}

export function ModelPicker({
  value,
  onChange,
  className,
}: {
  value: string | null | undefined
  onChange: (model: string) => void
  className?: string
}) {
  const { agentModels, canConfigureModels, deploymentMode } = useAuth()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")

  if (!value) return null

  const names = shortNames(agentModels)
  const label = names[value] ?? value

  if (agentModels.length < 2) {
    return (
      <span title={value} className={cn("px-2 text-xs text-muted-foreground", className)}>
        {label}
      </span>
    )
  }

  const showFooter = canConfigureModels
  const target = modelsTarget(deploymentMode)
  const filtered = filterModels(agentModels, names, query)

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) setQuery("")
      }}
    >
      <PopoverTrigger
        title={value}
        className={cn(
          "flex h-7 max-w-40 items-center gap-1 rounded-md border border-transparent bg-transparent px-2 text-xs text-muted-foreground outline-hidden hover:bg-list-item-hover focus-visible:ring-3 focus-visible:ring-ring/50",
          className,
        )}
      >
        <span className="truncate">{label}</span>
        <ChevronDown className="size-3.5 shrink-0" />
      </PopoverTrigger>
      <PopoverContent align="start" className="w-64 p-0">
        <Command items={filtered} value={query} onValueChange={setQuery}>
          <CommandInput placeholder="Search models…" />
          <CommandList>
            <CommandEmpty>No models found.</CommandEmpty>
            {filtered.map((id) => {
              const { prefix } = splitModelId(id)
              const isDefault = id === agentModels[0]
              return (
                <CommandItem
                  key={id}
                  value={id}
                  onClick={() => {
                    onChange(id)
                    setOpen(false)
                    setQuery("")
                  }}
                >
                  <div className="flex min-w-0 flex-1 flex-col">
                    <span className="truncate">{names[id]}</span>
                    {prefix && (
                      <span className="truncate text-xs text-muted-foreground">{prefix}</span>
                    )}
                  </div>
                  {isDefault && <Badge variant="secondary">default</Badge>}
                  {id === value && <Check className="size-4 shrink-0" aria-label="Current model" />}
                </CommandItem>
              )
            })}
          </CommandList>
        </Command>
        {showFooter &&
          (target.kind === "dialog" ? (
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                openSettings(target.section)
              }}
              className={footerClass}
            >
              Manage models…
            </button>
          ) : (
            <Link to={target.to} onClick={() => setOpen(false)} className={footerClass}>
              Manage models…
            </Link>
          ))}
      </PopoverContent>
    </Popover>
  )
}
