import { ChevronDown } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Switch } from "@/components/ui/switch"

/** The glance toolbar: rule filter, status counts, Dim cached, and the console toggle. */
export function ExecutionToolbar({
  allRules,
  rules,
  onRules,
  counts,
  dimCached,
  onDimCached,
  consoleOpen,
  consoleLines,
  onConsole,
}: {
  allRules: string[]
  rules: string[]
  onRules(rules: string[]): void
  counts: { running: number; failed: number; cached: number }
  dimCached: boolean
  onDimCached(on: boolean): void
  consoleOpen: boolean
  consoleLines: number | null
  onConsole(): void
}) {
  const picked = new Set(rules)
  const toggle = (rule: string) =>
    onRules(allRules.filter((r) => (r === rule ? !picked.has(r) : picked.has(r))))
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-2 px-3 py-2">
      <Popover>
        <PopoverTrigger render={<Button variant="outline" size="xs" />}>
          {rules.length === 0 ? "All rules" : `${rules.length} of ${allRules.length} rules`}
          <ChevronDown />
        </PopoverTrigger>
        <PopoverContent align="start" className="max-h-72 w-60 gap-1 overflow-y-auto p-1.5">
          {allRules.map((rule) => (
            <label
              key={rule}
              className="flex cursor-pointer items-center gap-2 rounded-sm px-1.5 py-1 font-mono text-xs hover:bg-muted"
            >
              <Checkbox checked={picked.has(rule)} onCheckedChange={() => toggle(rule)} />
              <span className="truncate">{rule}</span>
            </label>
          ))}
        </PopoverContent>
      </Popover>
      {counts.running > 0 && <Badge variant="info">{counts.running} running</Badge>}
      {counts.failed > 0 && <Badge variant="destructive">{counts.failed} failed</Badge>}
      {counts.cached > 0 && <Badge variant="muted">{counts.cached} cached</Badge>}
      <span className="ml-auto flex items-center gap-3">
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground max-md:min-h-11">
          <Switch size="sm" checked={dimCached} onCheckedChange={onDimCached} />
          Dim cached
        </label>
        <Button
          variant="outline"
          size="xs"
          className="max-md:min-h-11"
          aria-pressed={consoleOpen}
          onClick={onConsole}
        >
          Console
          {consoleLines !== null && ` · ${consoleLines} ${consoleLines === 1 ? "line" : "lines"}`}
        </Button>
      </span>
    </div>
  )
}
